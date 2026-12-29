"""
Sales Commission API - Scenario 28A
REST endpoints for Monthly Branch Sales Summary and Sales Officer Commission
"""
from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy.orm import Session
from typing import Annotated, List, Optional

from app.db.session import get_db
from app.auth.dependencies import get_current_user, get_user_branch_codes
from app.auth.models import User
from app.auth.rbac import Permissions, require_permission
from app.modules.hr import sales_commission_schemas as schemas
from app.modules.hr.sales_commission_models import MonthlyBranchSalesSummary, SalesOfficerMonthlyCommission
from app.modules.hr.sales_commission_service import SalesCommissionService

RowId = Annotated[int, Path(ge=1, le=2_147_483_647)]

router = APIRouter(prefix="/sales-commissions", tags=["sales-commissions"])


def _user_scope(user: User) -> Optional[List[str]]:
    """Branch codes the user may see (None = all)."""
    return None if user.is_superuser else get_user_branch_codes(user)


def _check_branch_param(user: User, branch_code: Optional[str]) -> None:
    scope = _user_scope(user)
    if branch_code and scope is not None and branch_code not in scope:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Access denied to branch: {branch_code}")


def _ensure_row_in_scope(db: Session, user: User, model, row_id: int, label: str) -> None:
    scope = _user_scope(user)
    if scope is None:
        return
    row = db.query(model.branch_code).filter(model.id == row_id).first()
    if row is None or row.branch_code not in scope:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{label} not found")


# =============================================================================
# Monthly Branch Sales Summary Endpoints
# =============================================================================

@router.post("/summaries/generate", response_model=List[schemas.MonthlyBranchSalesSummaryResponse], dependencies=[Depends(require_permission(*Permissions.HR_SALES_COMMISSION_CREATE))])
def generate_monthly_summary(
    data: schemas.MonthlyBranchSalesSummaryCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Step 1: Generate monthly sales summary for branches.
    Calculates revenue, COGS, returns, discounts, net revenue, and gross profit.
    If branch_code is None, generates for all branches the user can access.
    """
    _check_branch_param(current_user, data.branch_code)
    service = SalesCommissionService(db)
    return service.generate_monthly_summary(data, current_user.id, branch_codes=_user_scope(current_user))


@router.get("/summaries", response_model=List[schemas.MonthlyBranchSalesSummaryResponse], dependencies=[Depends(require_permission(*Permissions.HR_SALES_COMMISSION_VIEW))])
def list_summaries(
    branch_code: Optional[str] = Query(None, max_length=20),
    fiscal_year: Optional[int] = Query(None, ge=2000, le=2100),
    fiscal_month: Optional[int] = Query(None, ge=1, le=12),
    status: Optional[str] = Query(None, max_length=30),
    skip: int = Query(0, ge=0, le=10_000_000),
    limit: int = Query(100, ge=1, le=5000),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List all monthly sales summaries with optional filters"""
    _check_branch_param(current_user, branch_code)
    service = SalesCommissionService(db)
    filters = schemas.SalesSummaryListFilter(
        branch_code=branch_code,
        branch_codes=_user_scope(current_user),
        fiscal_year=fiscal_year,
        fiscal_month=fiscal_month,
        status=status,
        skip=skip,
        limit=limit,
    )
    return service.list_summaries(filters)


@router.get("/summaries/{summary_id}", response_model=schemas.MonthlyBranchSalesSummaryWithCommissions, dependencies=[Depends(require_permission(*Permissions.HR_SALES_COMMISSION_VIEW))])
def get_summary(
    summary_id: RowId,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get a single summary with its associated commissions"""
    _ensure_row_in_scope(db, current_user, MonthlyBranchSalesSummary, summary_id, "Summary")
    service = SalesCommissionService(db)
    return service.get_summary(summary_id)


@router.post("/summaries/{summary_id}/finalize", response_model=schemas.MonthlyBranchSalesSummaryResponse, dependencies=[Depends(require_permission(*Permissions.HR_SALES_COMMISSION_UPDATE))])
def finalize_summary(
    summary_id: RowId,
    data: schemas.FinalizeSummaryRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Step 2: Finance Accountant finalizes the summary after review.
    This enables commission calculation.
    """
    _ensure_row_in_scope(db, current_user, MonthlyBranchSalesSummary, summary_id, "Summary")
    service = SalesCommissionService(db)
    return service.finalize_summary(summary_id, data, current_user.id)


@router.post("/summaries/{summary_id}/calculate-commissions", response_model=List[schemas.SalesOfficerCommissionResponse], dependencies=[Depends(require_permission(*Permissions.HR_SALES_COMMISSION_CREATE))])
def calculate_commissions(
    summary_id: RowId,
    commission_percentage: Optional[float] = Query(None, gt=0, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Step 3: Calculate individual commissions for each Sales Officer in the branch.
    Formula: Individual = (Branch Gross Profit × Commission %) ÷ Number of Sales Officers
    
    Only runs if summary is finalized. No commission if branch made a loss.
    """
    _ensure_row_in_scope(db, current_user, MonthlyBranchSalesSummary, summary_id, "Summary")
    service = SalesCommissionService(db)
    from decimal import Decimal
    comm_pct = Decimal(str(commission_percentage)) if commission_percentage else None
    return service.calculate_commissions(summary_id, comm_pct)


# =============================================================================
# Sales Officer Commission Endpoints
# =============================================================================

@router.get("/commissions", response_model=List[schemas.SalesOfficerCommissionResponse], dependencies=[Depends(require_permission(*Permissions.HR_SALES_COMMISSION_VIEW))])
def list_commissions(
    employee_id: Optional[int] = Query(None, ge=1, le=2_147_483_647),
    branch_code: Optional[str] = Query(None, max_length=20),
    fiscal_year: Optional[int] = Query(None, ge=2000, le=2100),
    fiscal_month: Optional[int] = Query(None, ge=1, le=12),
    status: Optional[str] = Query(None, max_length=30),
    monthly_sales_summary_id: Optional[int] = Query(None, ge=1, le=2_147_483_647),
    skip: int = Query(0, ge=0, le=10_000_000),
    limit: int = Query(100, ge=1, le=5000),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List all commission records with optional filters"""
    _check_branch_param(current_user, branch_code)
    service = SalesCommissionService(db)
    filters = schemas.SalesCommissionListFilter(
        employee_id=employee_id,
        branch_code=branch_code,
        branch_codes=_user_scope(current_user),
        fiscal_year=fiscal_year,
        fiscal_month=fiscal_month,
        status=status,
        monthly_sales_summary_id=monthly_sales_summary_id,
        skip=skip,
        limit=limit,
    )
    return service.list_commissions(filters)


@router.get("/commissions/{commission_id}", response_model=schemas.SalesOfficerCommissionResponse, dependencies=[Depends(require_permission(*Permissions.HR_SALES_COMMISSION_VIEW))])
def get_commission(
    commission_id: RowId,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get a single commission record by ID"""
    _ensure_row_in_scope(db, current_user, SalesOfficerMonthlyCommission, commission_id, "Commission")
    service = SalesCommissionService(db)
    return service.get_commission(commission_id)


@router.post("/commissions/{commission_id}/approve", response_model=schemas.SalesOfficerCommissionResponse, dependencies=[Depends(require_permission(*Permissions.COMMISSION_PAYMENT_APPROVAL_APPROVE))])
def approve_commission(
    commission_id: RowId,
    data: schemas.ApproveCommissionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Step 5: Finance Manager approves an individual commission.
    Commission becomes ready for payroll inclusion.
    """
    _ensure_row_in_scope(db, current_user, SalesOfficerMonthlyCommission, commission_id, "Commission")
    service = SalesCommissionService(db)
    return service.approve_commission(commission_id, data, current_user.id)


@router.post("/commissions/bulk-approve", response_model=List[schemas.SalesOfficerCommissionResponse], dependencies=[Depends(require_permission(*Permissions.COMMISSION_PAYMENT_APPROVAL_APPROVE))])
def bulk_approve_commissions(
    data: schemas.BulkApproveCommissionsRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Bulk approve multiple commissions at once"""
    for commission_id in data.commission_ids:
        _ensure_row_in_scope(db, current_user, SalesOfficerMonthlyCommission, commission_id, "Commission")
    service = SalesCommissionService(db)
    return service.bulk_approve_commissions(data, current_user.id)


@router.post("/commissions/{commission_id}/reject", response_model=schemas.SalesOfficerCommissionResponse, dependencies=[Depends(require_permission(*Permissions.COMMISSION_PAYMENT_APPROVAL_APPROVE))])
def reject_commission(
    commission_id: RowId,
    data: schemas.RejectCommissionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Reject a commission with reason"""
    _ensure_row_in_scope(db, current_user, SalesOfficerMonthlyCommission, commission_id, "Commission")
    service = SalesCommissionService(db)
    return service.reject_commission(commission_id, data, current_user.id)


# =============================================================================
# Payroll Integration Endpoints
# =============================================================================

@router.get("/payroll-ready", response_model=List[schemas.SalesOfficerCommissionResponse], dependencies=[Depends(require_permission(*Permissions.HR_SALES_COMMISSION_VIEW))])
def get_commissions_for_payroll(
    fiscal_year: int = Query(..., ge=2000, le=2100),
    fiscal_month: int = Query(..., ge=1, le=12),
    employee_id: Optional[int] = Query(None, ge=1, le=2_147_483_647),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Step 6: Get approved commissions ready for payroll.
    Used by Payroll system to include in employee salary.
    """
    service = SalesCommissionService(db)
    return service.get_approved_commissions_for_payroll(fiscal_year, fiscal_month, employee_id, _user_scope(current_user))


@router.post("/commissions/{commission_id}/mark-paid", response_model=schemas.SalesOfficerCommissionResponse, dependencies=[Depends(require_permission(*Permissions.HR_SALES_COMMISSION_UPDATE))])
def mark_commission_paid(
    commission_id: RowId,
    payroll_id: int = Query(..., ge=1, le=2_147_483_647),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Mark commission as paid and link to payroll record"""
    _ensure_row_in_scope(db, current_user, SalesOfficerMonthlyCommission, commission_id, "Commission")
    service = SalesCommissionService(db)
    return service.mark_commission_as_paid(commission_id, payroll_id, current_user.id)


# =============================================================================
# Dashboard / Analytics Endpoints
# =============================================================================

@router.get("/dashboard/stats", response_model=schemas.CommissionDashboardStats, dependencies=[Depends(require_permission(*Permissions.HR_SALES_COMMISSION_VIEW))])
def get_dashboard_stats(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get overview statistics for commission dashboard"""
    service = SalesCommissionService(db)
    return service.get_dashboard_stats(_user_scope(current_user))
