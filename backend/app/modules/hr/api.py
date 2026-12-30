"""HR endpoints: deductions, reimbursements, payroll, salary profiles, promotions, asset assignments.

Every route needs the permission of the data it touches (the router-level hr_dashboard:view only opens
the dashboard); ids and list sizes are bounded. Reimbursements are scoped by the claim's branch; the other
per-employee records by the employee's home branch (app/modules/hr/scope.py). Payroll batches are company-wide;
the records and statutory returns inside a batch are limited to the user's branches.
"""
from datetime import date
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Depends, Path, Query, status
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user, get_user_branch_filter
from app.auth.models import User
from app.auth.rbac import Permissions, require_any_permission, require_permission
from app.db.session import get_db
from app.modules.employees.models import EmployeePayroll, EmployeePromotions, EmployeesAssets, EmployeeSalaryProfile, SalaryRevision
from app.modules.hr import schemas, service
from app.modules.hr.models import HREmployeeLoan, SalaryDeductions
from app.modules.hr.scope import branches_of, need_employee, need_row

RowId = Annotated[int, Path(ge=1, le=2_147_483_647)]
EmpCode = Annotated[Optional[str], Query(max_length=50)]
Skip = Annotated[int, Query(ge=0, le=10_000_000)]
Limit = Annotated[int, Query(ge=1, le=5000)]

router = APIRouter(
    prefix="/hr",
    tags=["hr"],
    dependencies=[Depends(require_permission(*Permissions.HR_DASHBOARD_VIEW))],
)

P = Permissions
SEE_DEDUCTIONS = Depends(require_permission(*P.DEDUCTION_VIEW))
SEE_REIMBURSEMENTS = Depends(require_any_permission(P.REIMBURSEMENT_VIEW, P.REIMBURSEMENT_APPROVAL_VIEW))
SEE_PAYROLL = Depends(require_any_permission(P.PAYROLL_VIEW, P.PAYROLL_PROCESSING_VIEW, P.PAYROLL_APPROVAL_VIEW))
SEE_SALARY = Depends(require_any_permission(P.SALARY_PROFILE_VIEW, P.PAYROLL_PROCESSING_VIEW))
SEE_PROMOTIONS = Depends(require_permission(*P.PROMOTION_VIEW))
SEE_ASSETS = Depends(require_permission(*P.HR_ASSET_VIEW))
# NIC, EPF and bank account numbers of everyone: for the people who run or approve payroll, not every payslip viewer
SEE_RETURNS = Depends(require_any_permission(P.PAYROLL_PROCESSING_VIEW, P.PAYROLL_APPROVAL_VIEW))


def _need(perm):
    return Depends(require_permission(*perm))


@router.get("/statistics", response_model=schemas.HRStatistics)
def get_hr_statistics(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Server-side aggregated KPI counts for the HR dashboard (limited to the user's branches)."""
    return service.HRStatisticsService(db).get_statistics(branches_of(current_user))


# ───────────────────────────── deductions ─────────────────────────────
@router.post("/deductions", response_model=schemas.SalaryDeduction, status_code=status.HTTP_201_CREATED, dependencies=[_need(P.DEDUCTION_CREATE)])
def create_salary_deduction(deduction: schemas.SalaryDeductionCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_employee(db, current_user, pk=deduction.employee_id, own="add deductions")
    return service.SalaryDeductionService(db).create_deduction(deduction, current_user.id)


@router.get("/deductions/{deduction_id}", response_model=schemas.SalaryDeduction, dependencies=[SEE_DEDUCTIONS])
def get_salary_deduction(deduction_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, SalaryDeductions, deduction_id, SalaryDeductions.employee_id, by="pk")
    return service.SalaryDeductionService(db).get_deduction(deduction_id)


@router.get("/deductions", response_model=List[schemas.SalaryDeduction], dependencies=[SEE_DEDUCTIONS])
def list_salary_deductions(
    employee_id: Optional[int] = Query(None, ge=1, le=2_147_483_647), skip: Skip = 0, limit: Limit = 100, db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    filters = schemas.HRListFilter(employee_id=str(employee_id) if employee_id else None, skip=skip, limit=limit)
    return service.SalaryDeductionService(db).list_deductions(filters, branches_of(current_user))


@router.put("/deductions/{deduction_id}", response_model=schemas.SalaryDeduction, dependencies=[_need(P.DEDUCTION_UPDATE)])
def update_salary_deduction(deduction_id: RowId, deduction: schemas.SalaryDeductionCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, SalaryDeductions, deduction_id, SalaryDeductions.employee_id, by="pk", own="change deductions")
    need_employee(db, current_user, pk=deduction.employee_id)
    return service.SalaryDeductionService(db).update_deduction(deduction_id, deduction, current_user.id)


@router.delete("/deductions/{deduction_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_need(P.DEDUCTION_DELETE)])
def delete_salary_deduction(deduction_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, SalaryDeductions, deduction_id, SalaryDeductions.employee_id, by="pk", own="remove deductions")
    service.SalaryDeductionService(db).delete_deduction(deduction_id, current_user.id)


# ───────────────────────────── reimbursements ─────────────────────────────
@router.post("/reimbursements", response_model=schemas.Reimbursement, status_code=status.HTTP_201_CREATED, dependencies=[_need(P.REIMBURSEMENT_CREATE)])
def create_reimbursement(reimbursement: schemas.ReimbursementCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Create a reimbursement claim with line items (total = sum of the items)."""
    return service.ReimbursementService(db).create_reimbursement(reimbursement, current_user)


@router.get("/reimbursements/{reimbursement_id}", response_model=schemas.Reimbursement, dependencies=[SEE_REIMBURSEMENTS])
def get_reimbursement(reimbursement_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    return service.ReimbursementService(db).get_reimbursement(reimbursement_id, current_user)


@router.get("/reimbursements", response_model=List[schemas.Reimbursement], dependencies=[SEE_REIMBURSEMENTS])
def list_reimbursements(
    employee_id: EmpCode = None,
    branch_code: Optional[str] = Query(None, max_length=20),
    status_filter: Optional[str] = Query(None, alias="status", max_length=30),
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    skip: Skip = 0,
    limit: Limit = 100,
    db: Session = Depends(get_db),
    branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    filters = schemas.ReimbursementListFilter(employee_id=employee_id, branch_code=branch_code, status=status_filter, date_from=date_from, date_to=date_to, skip=skip, limit=limit)
    return service.ReimbursementService(db).list_reimbursements(filters, branches)


@router.patch("/reimbursements/{reimbursement_id}", response_model=schemas.Reimbursement, dependencies=[_need(P.REIMBURSEMENT_UPDATE)])
def update_reimbursement(reimbursement_id: RowId, reimbursement: schemas.ReimbursementUpdate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    return service.ReimbursementService(db).update_reimbursement(reimbursement_id, reimbursement, current_user)


@router.post("/reimbursements/{reimbursement_id}/submit", response_model=schemas.Reimbursement,
             dependencies=[Depends(require_any_permission(P.REIMBURSEMENT_CREATE, P.REIMBURSEMENT_UPDATE))])
def submit_reimbursement(reimbursement_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    return service.ReimbursementService(db).submit_reimbursement(reimbursement_id, current_user)


@router.post("/reimbursements/{reimbursement_id}/approve", response_model=schemas.Reimbursement, dependencies=[_need(P.REIMBURSEMENT_APPROVAL_APPROVE)])
def approve_reimbursement(reimbursement_id: RowId, data: schemas.ReimbursementApprove, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    result = service.ReimbursementService(db).approve_reimbursement(reimbursement_id, data, current_user)
    _notify_employee(db, result.employee_id, "Reimbursement approved", f"{result.reimbursement_no} was approved.", "success", "/hr/reimbursements", current_user.id)
    return result


@router.post("/reimbursements/{reimbursement_id}/reject", response_model=schemas.Reimbursement, dependencies=[_need(P.REIMBURSEMENT_APPROVAL_APPROVE)])
def reject_reimbursement(reimbursement_id: RowId, data: schemas.ReimbursementReject, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    result = service.ReimbursementService(db).reject_reimbursement(reimbursement_id, data, current_user)
    _notify_employee(db, result.employee_id, "Reimbursement rejected", f"{result.reimbursement_no} was rejected: {data.rejection_reason}", "error", "/hr/reimbursements", current_user.id)
    return result


@router.post("/reimbursements/{reimbursement_id}/verify", response_model=schemas.Reimbursement, dependencies=[_need(P.REIMBURSEMENT_APPROVAL_APPROVE)])
def verify_reimbursement(reimbursement_id: RowId, data: schemas.ReimbursementVerify, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    return service.ReimbursementService(db).verify_reimbursement(reimbursement_id, data, current_user)


@router.post("/reimbursements/{reimbursement_id}/pay", response_model=schemas.Reimbursement, dependencies=[_need(P.REIMBURSEMENT_APPROVAL_APPROVE)])
def process_reimbursement_payment(reimbursement_id: RowId, data: schemas.ReimbursementPayment, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    return service.ReimbursementService(db).process_payment(reimbursement_id, data, current_user)


@router.delete("/reimbursements/{reimbursement_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_need(P.REIMBURSEMENT_DELETE)])
def delete_reimbursement(reimbursement_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    service.ReimbursementService(db).delete_reimbursement(reimbursement_id, current_user)


# ───────────────────────────── payroll ─────────────────────────────
@router.post("/payroll", response_model=schemas.EmployeePayrollResponse, status_code=status.HTTP_201_CREATED, dependencies=[_need(P.PAYROLL_CREATE)])
def create_payroll(payroll: schemas.EmployeePayrollCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """A manual payroll record (outside a payroll run). Gross / deductions / net are computed by the server."""
    need_employee(db, current_user, code=payroll.employee_id, own="enter pay")
    return service.PayrollService(db).create_payroll(payroll, current_user.id)


# NOTE: static /payroll/batches routes MUST be declared before /payroll/{payroll_id}.
@router.get("/payroll/batches", response_model=List[schemas.PayrollBatchResponse], dependencies=[SEE_PAYROLL])
def list_payroll_batches(
    payroll_month: Optional[int] = Query(None, ge=1, le=12),
    payroll_year: Optional[int] = Query(None, ge=2000, le=2100),
    status_filter: Optional[str] = Query(None, alias="status", max_length=30),
    skip: Skip = 0,
    limit: Limit = 100,
    db: Session = Depends(get_db),
):
    filters = schemas.PayrollBatchListFilter(payroll_month=payroll_month, payroll_year=payroll_year, status=status_filter, skip=skip, limit=limit)
    return service.PayrollService(db).list_batches(filters)


@router.get("/payroll/batches/{batch_id}", response_model=schemas.PayrollBatchResponse, dependencies=[SEE_PAYROLL])
def get_payroll_batch(batch_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    return service.PayrollService(db, branches_of(current_user)).get_batch(batch_id)


@router.get("/payroll/{payroll_id}", response_model=schemas.EmployeePayrollResponse, dependencies=[SEE_PAYROLL])
def get_payroll(payroll_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, EmployeePayroll, payroll_id, EmployeePayroll.employee_id)
    return service.PayrollService(db).get_payroll(payroll_id)


@router.get("/payroll", response_model=List[schemas.EmployeePayrollResponse], dependencies=[SEE_PAYROLL])
def list_payrolls(employee_id: EmpCode = None, skip: Skip = 0, limit: Limit = 100, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    filters = schemas.HRListFilter(employee_id=employee_id, skip=skip, limit=limit)
    return service.PayrollService(db).list_payrolls(filters, branches_of(current_user))


@router.put("/payroll/{payroll_id}", response_model=schemas.EmployeePayrollResponse, dependencies=[_need(P.PAYROLL_UPDATE)])
def update_payroll(payroll_id: RowId, payroll: schemas.EmployeePayrollCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, EmployeePayroll, payroll_id, EmployeePayroll.employee_id, own="change pay")
    need_employee(db, current_user, code=payroll.employee_id)
    return service.PayrollService(db).update_payroll(payroll_id, payroll, current_user.id)


@router.delete("/payroll/{payroll_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_need(P.PAYROLL_DELETE)])
def delete_payroll(payroll_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, EmployeePayroll, payroll_id, EmployeePayroll.employee_id, own="remove pay")
    service.PayrollService(db).delete_payroll(payroll_id, current_user.id)


@router.post("/payroll/run", response_model=schemas.PayrollBatchResponse, status_code=status.HTTP_201_CREATED, dependencies=[_need(P.PAYROLL_PROCESSING_CREATE)])
def trigger_payroll_run(data: schemas.PayrollRunRequest, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Generate payroll records for every employee in service who has a salary profile."""
    return service.PayrollService(db, branches_of(current_user)).trigger_payroll_run(data, current_user.id)


@router.post("/payroll/batches/{batch_id}/submit", response_model=schemas.PayrollBatchResponse, dependencies=[_need(P.PAYROLL_PROCESSING_CREATE)])
def submit_payroll_batch(batch_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    result = service.PayrollService(db, branches_of(current_user)).submit_batch(batch_id, current_user.id)
    from app.modules.notifications import events
    events.tell_permission_holders(
        *P.PAYROLL_APPROVAL_APPROVE,
        title="Payroll submitted",
        message=f"Payroll batch {result.batch_no} is waiting for approval.",
        category="hr",
        notification_type="warning",
        action_url="/hr/approvals/payroll-approvals",
        exclude_user_id=current_user.id,
    )
    return result


@router.post("/payroll/batches/{batch_id}/approve", response_model=schemas.PayrollBatchResponse, dependencies=[_need(P.PAYROLL_APPROVAL_APPROVE)])
def approve_payroll_batch(batch_id: RowId, data: schemas.PayrollBatchApprove, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    result = service.PayrollService(db, branches_of(current_user)).approve_batch(batch_id, data, current_user)
    from app.modules.notifications import dispatcher as notify
    if result.created_by and result.created_by != current_user.id:
        notify.user(result.created_by, title="Payroll Approved", message=f"Payroll batch {result.batch_no} was approved.",
                    notification_type=notify.SUCCESS, category=notify.HR, action_url="/hr/payroll")
    return result


@router.post("/payroll/batches/{batch_id}/reject", response_model=schemas.PayrollBatchResponse, dependencies=[_need(P.PAYROLL_APPROVAL_APPROVE)])
def reject_payroll_batch(batch_id: RowId, data: schemas.PayrollBatchReject, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    result = service.PayrollService(db, branches_of(current_user)).reject_batch(batch_id, data, current_user.id)
    from app.modules.notifications import dispatcher as notify
    if result.created_by and result.created_by != current_user.id:
        notify.user(result.created_by, title="Payroll Rejected", message=f"Payroll batch {result.batch_no} was rejected: {data.rejection_reason}",
                    notification_type=notify.WARNING, category=notify.HR, action_url="/hr/payroll")
    return result


@router.post("/payroll/batches/{batch_id}/process-payment", response_model=schemas.PayrollBatchResponse, dependencies=[_need(P.PAYROLL_PROCESSING_CREATE)])
def process_salary_payment(batch_id: RowId, data: schemas.PayrollBatchProcessPayment, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    result = service.PayrollService(db, branches_of(current_user)).process_salary_payment(batch_id, data, current_user.id)
    from app.modules.notifications import events
    events.tell_user(result.created_by, title="Salaries paid", message=f"Payroll batch {result.batch_no} salaries were paid.", category="hr", notification_type="success", action_url="/hr/payroll", exclude_user_id=current_user.id)
    return result


@router.post("/payroll/batches/{batch_id}/process-statutory", response_model=schemas.PayrollBatchResponse, dependencies=[_need(P.PAYROLL_PROCESSING_CREATE)])
def process_statutory_payment(batch_id: RowId, data: schemas.PayrollBatchProcessStatutory, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    result = service.PayrollService(db, branches_of(current_user)).process_statutory_payment(batch_id, data, current_user.id)
    from app.modules.notifications import events
    events.tell_user(result.created_by, title="Statutory payment recorded", message=f"Payroll batch {result.batch_no} statutory payment was recorded.", category="hr", notification_type="info", action_url="/hr/payroll", exclude_user_id=current_user.id)
    return result


@router.post("/payroll/batches/{batch_id}/complete", response_model=schemas.PayrollBatchResponse, dependencies=[_need(P.PAYROLL_PROCESSING_CREATE)])
def complete_payroll_batch(batch_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    result = service.PayrollService(db, branches_of(current_user)).complete_batch(batch_id, current_user.id)
    from app.modules.notifications import events
    events.tell_user(result.created_by, title="Payroll completed", message=f"Payroll batch {result.batch_no} is complete.", category="hr", notification_type="success", action_url="/hr/payroll", exclude_user_id=current_user.id)
    return result


@router.post("/payroll/batches/{batch_id}/cancel", response_model=schemas.PayrollBatchResponse, dependencies=[_need(P.PAYROLL_PROCESSING_CREATE)])
def cancel_payroll_batch(batch_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    return service.PayrollService(db, branches_of(current_user)).cancel_batch(batch_id, current_user.id)


# ───────────────────────────── salary profiles ─────────────────────────────
@router.post("/salary-profiles", response_model=schemas.EmployeeSalaryProfile, status_code=status.HTTP_201_CREATED, dependencies=[_need(P.SALARY_PROFILE_CREATE)])
def create_salary_profile(profile: schemas.EmployeeSalaryProfileCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_employee(db, current_user, code=profile.employee_id, own="set the salary")
    return service.SalaryProfileService(db).create_profile(profile, current_user.id)


@router.get("/salary-profiles", response_model=List[schemas.EmployeeSalaryProfile], dependencies=[SEE_SALARY])
def list_salary_profiles(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    return service.SalaryProfileService(db).list_profiles(branches_of(current_user))


@router.get("/salary-profiles/{profile_id}", response_model=schemas.EmployeeSalaryProfile, dependencies=[SEE_SALARY])
def get_salary_profile(profile_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, EmployeeSalaryProfile, profile_id, EmployeeSalaryProfile.employee_id)
    return service.SalaryProfileService(db).get_profile(profile_id)


@router.get("/employees/{employee_id}/salary-profile", response_model=schemas.EmployeeSalaryProfile, dependencies=[SEE_SALARY])
def get_employee_salary_profile(employee_id: Annotated[str, Path(min_length=1, max_length=50)], db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_employee(db, current_user, code=employee_id)
    return service.SalaryProfileService(db).get_by_employee(employee_id)


@router.put("/salary-profiles/{profile_id}", response_model=schemas.EmployeeSalaryProfile, dependencies=[_need(P.SALARY_PROFILE_UPDATE)])
def update_salary_profile(profile_id: RowId, profile: schemas.EmployeeSalaryProfileCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, EmployeeSalaryProfile, profile_id, EmployeeSalaryProfile.employee_id, own="change the salary")
    need_employee(db, current_user, code=profile.employee_id)
    return service.SalaryProfileService(db).update_profile(profile_id, profile, current_user.id)


@router.delete("/salary-profiles/{profile_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_need(P.SALARY_PROFILE_DELETE)])
def delete_salary_profile(profile_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, EmployeeSalaryProfile, profile_id, EmployeeSalaryProfile.employee_id, own="remove the salary")
    service.SalaryProfileService(db).delete_profile(profile_id, current_user.id)


# ───────────────────────────── promotions ─────────────────────────────
@router.post("/promotions", response_model=schemas.EmployeePromotion, status_code=status.HTTP_201_CREATED, dependencies=[_need(P.PROMOTION_CREATE)])
def create_promotion(promotion: schemas.EmployeePromotionCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_employee(db, current_user, code=promotion.employee_id, own="record a promotion")
    result = service.PromotionService(db).create_promotion(promotion, current_user.id)
    _notify_employee(db, result.employee_id, "Promotion recorded", f"You were appointed {result.designation}.", "success", "/hr/promotions", current_user.id)
    return result


@router.get("/promotions/{promotion_id}", response_model=schemas.EmployeePromotion, dependencies=[SEE_PROMOTIONS])
def get_promotion(promotion_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, EmployeePromotions, promotion_id, EmployeePromotions.employee_id)
    return service.PromotionService(db).get_promotion(promotion_id)


@router.get("/promotions", response_model=List[schemas.EmployeePromotion], dependencies=[SEE_PROMOTIONS])
def list_promotions(employee_id: EmpCode = None, date_from: Optional[date] = None, date_to: Optional[date] = None, skip: Skip = 0, limit: Limit = 100, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    filters = schemas.HRListFilter(employee_id=employee_id, date_from=date_from, date_to=date_to, skip=skip, limit=limit)
    return service.PromotionService(db).list_promotions(filters, branches_of(current_user))


@router.put("/promotions/{promotion_id}", response_model=schemas.EmployeePromotion, dependencies=[_need(P.PROMOTION_UPDATE)])
def update_promotion(promotion_id: RowId, promotion: schemas.EmployeePromotionCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, EmployeePromotions, promotion_id, EmployeePromotions.employee_id, own="change a promotion")
    need_employee(db, current_user, code=promotion.employee_id)
    return service.PromotionService(db).update_promotion(promotion_id, promotion, current_user.id)


@router.delete("/promotions/{promotion_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_need(P.PROMOTION_DELETE)])
def delete_promotion(promotion_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, EmployeePromotions, promotion_id, EmployeePromotions.employee_id, own="remove a promotion")
    service.PromotionService(db).delete_promotion(promotion_id, current_user.id)


# ───────────────────────────── employee assets ─────────────────────────────
def _need_asset_branch(db: Session, user: User, asset_id: int) -> None:
    from app.modules.inventory.models import CompanyAssets

    service._branch_access(user, db.query(CompanyAssets.branch_code).filter(CompanyAssets.id == asset_id).scalar())


@router.post("/employee-assets", response_model=schemas.EmployeeAsset, status_code=status.HTTP_201_CREATED, dependencies=[_need(P.HR_ASSET_CREATE)])
def create_asset_assignment(asset: schemas.EmployeeAssetCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_employee(db, current_user, code=asset.employee_id)
    _need_asset_branch(db, current_user, asset.asset_id)
    result = service.EmployeeAssetService(db).create_asset_assignment(asset, current_user.id)
    _notify_employee(db, result.employee_id, "Asset assigned", "A company asset was assigned to you.", "info", "/hr/assets", current_user.id)
    return result


@router.get("/employee-assets/{assignment_id}", response_model=schemas.EmployeeAsset, dependencies=[SEE_ASSETS])
def get_asset_assignment(assignment_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, EmployeesAssets, assignment_id, EmployeesAssets.employee_id)
    return service.EmployeeAssetService(db).get_asset_assignment(assignment_id)


@router.get("/employee-assets", response_model=List[schemas.EmployeeAsset], dependencies=[SEE_ASSETS])
def list_asset_assignments(employee_id: EmpCode = None, skip: Skip = 0, limit: Limit = 100, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    filters = schemas.HRListFilter(employee_id=employee_id, skip=skip, limit=limit)
    return service.EmployeeAssetService(db).list_asset_assignments(filters, branches_of(current_user))


@router.put("/employee-assets/{assignment_id}", response_model=schemas.EmployeeAsset, dependencies=[_need(P.HR_ASSET_UPDATE)])
def update_asset_assignment(assignment_id: RowId, asset: schemas.EmployeeAssetCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, EmployeesAssets, assignment_id, EmployeesAssets.employee_id)
    need_employee(db, current_user, code=asset.employee_id)
    return service.EmployeeAssetService(db).update_asset_assignment(assignment_id, asset, current_user.id)


@router.delete("/employee-assets/{assignment_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_need(P.HR_ASSET_DELETE)])
def delete_asset_assignment(assignment_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, EmployeesAssets, assignment_id, EmployeesAssets.employee_id)
    service.EmployeeAssetService(db).delete_asset_assignment(assignment_id, current_user.id)


# ───────────────────────────── salary history ─────────────────────────────
@router.get("/employees/{employee_id}/salary-revisions", dependencies=[SEE_SALARY])
def list_salary_revisions(employee_id: Annotated[str, Path(min_length=1, max_length=50)], db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Effective-dated salary history, newest first."""
    need_employee(db, current_user, code=employee_id)
    return service.SalaryProfileService(db).revisions(employee_id)


@router.delete("/salary-revisions/{revision_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_need(P.SALARY_PROFILE_UPDATE)])
def delete_salary_revision(revision_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, SalaryRevision, revision_id, SalaryRevision.employee_id, own="change the salary history")
    service.SalaryProfileService(db).delete_revision(revision_id, current_user.id)


# ───────────────────────────── payroll settings ─────────────────────────────
@router.get("/payroll-settings", response_model=schemas.PayrollSettingsOut, dependencies=[SEE_PAYROLL])
def get_payroll_settings(db: Session = Depends(get_db)):
    from app.modules.hr.sl_payroll import payroll_settings
    row = payroll_settings(db)
    db.commit()
    return row


@router.put("/payroll-settings", response_model=schemas.PayrollSettingsOut, dependencies=[_need(P.HR_SETUP_UPDATE)])
def update_payroll_settings(data: schemas.PayrollSettingsIn, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    from app.modules.hr.sl_payroll import update_payroll_settings as save
    return save(db, data, current_user.id)


# ───────────────────────────── statutory returns ─────────────────────────────
@router.get("/payroll/batches/{batch_id}/returns/{kind}", dependencies=[SEE_RETURNS])
def get_statutory_return(batch_id: RowId, kind: Literal["epf", "etf", "apit", "bank"], db: Session = Depends(get_db),
                         current_user: User = Depends(get_current_user)):
    """EPF Form C, ETF R4, APIT schedule or the bank salary-transfer list of a payroll batch
    (a branch-scoped user gets only their branches' employees)."""
    from app.modules.hr.sl_payroll import statutory_return
    return statutory_return(db, batch_id, kind, branches_of(current_user))


@router.get("/payroll/batches/{batch_id}/returns/{kind}/csv", dependencies=[SEE_RETURNS])
def download_statutory_return(batch_id: RowId, kind: Literal["epf", "etf", "apit", "bank"], db: Session = Depends(get_db),
                              current_user: User = Depends(get_current_user)):
    from fastapi.responses import Response
    from app.modules.hr.sl_payroll import statutory_csv, statutory_return
    data = statutory_return(db, batch_id, kind, branches_of(current_user))
    name = {"epf": "EPF_Form_C", "etf": "ETF_R4", "apit": "APIT_Schedule", "bank": "Salary_Bank_Transfer"}[kind]
    return Response(content=statutory_csv(data), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}_{data["batch_no"]}.csv"'})


# ───────────────────────────── final settlement ─────────────────────────────
@router.get("/employees/{employee_pk}/final-settlement", dependencies=[SEE_PAYROLL])
def get_final_settlement(employee_pk: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Gratuity, loans still owed and assets not returned for a leaving employee."""
    from fastapi import HTTPException
    from app.modules.employees.models import Employee
    from app.modules.hr.sl_payroll import final_settlement
    emp = db.query(Employee).filter(Employee.id == employee_pk).first()
    if not emp:
        raise HTTPException(status_code=404, detail="Employee not found")
    service._branch_access(current_user, emp.branch_code)
    return final_settlement(db, emp)


# ───────────────────────────── loans / advances ─────────────────────────────
@router.get("/loans", dependencies=[SEE_DEDUCTIONS])
def list_loans(status_filter: Optional[Literal["active", "settled", "cancelled"]] = Query(None, alias="status"),
               employee_pk: Optional[int] = Query(None, ge=1, le=2_147_483_647),
               loan_type: Optional[Literal["loan", "advance"]] = None, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    from app.modules.hr.loans import LoanService
    return LoanService(db).list(status_filter, employee_pk, loan_type, branches_of(current_user))


@router.get("/loans/{loan_id}", dependencies=[SEE_DEDUCTIONS])
def get_loan(loan_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, HREmployeeLoan, loan_id, HREmployeeLoan.employee_pk, by="pk")
    from app.modules.hr.loans import LoanService
    return LoanService(db).get(loan_id)


@router.post("/loans", status_code=status.HTTP_201_CREATED, dependencies=[_need(P.DEDUCTION_CREATE)])
def create_loan(data: schemas.LoanIn, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_employee(db, current_user, pk=data.employee_pk, own="issue a loan")
    from app.modules.employees.models import Employee
    from app.modules.hr.loans import LoanService
    from app.modules.notifications import events
    created = LoanService(db).create(data, current_user)
    emp = db.query(Employee).filter(Employee.id == created["employee_pk"]).first()
    if emp:
        events.tell_user(emp.user_id, title="Loan recorded", message=f"{created['loan_no']} for Rs. {created['amount']} was recorded.", category="hr", notification_type="info", action_url="/hr/loans", exclude_user_id=current_user.id)
    return created


@router.put("/loans/{loan_id}", dependencies=[_need(P.DEDUCTION_UPDATE)])
def update_loan(loan_id: RowId, data: schemas.LoanUpdate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, HREmployeeLoan, loan_id, HREmployeeLoan.employee_pk, by="pk", own="change a loan")
    from app.modules.hr.loans import LoanService
    return LoanService(db).update(loan_id, data, current_user)


@router.post("/loans/{loan_id}/repay", dependencies=[_need(P.DEDUCTION_UPDATE)])
def repay_loan(loan_id: RowId, data: schemas.LoanRepaymentIn, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, HREmployeeLoan, loan_id, HREmployeeLoan.employee_pk, by="pk", own="record a loan repayment")
    from app.modules.hr.loans import LoanService
    return LoanService(db).repay(loan_id, data, current_user)


@router.post("/loans/{loan_id}/cancel", dependencies=[_need(P.DEDUCTION_DELETE)])
def cancel_loan(loan_id: RowId, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    need_row(db, current_user, HREmployeeLoan, loan_id, HREmployeeLoan.employee_pk, by="pk", own="cancel a loan")
    from app.modules.hr.loans import LoanService
    return LoanService(db).cancel(loan_id, current_user)


def _notify_employee(db, employee_code: str, title: str, message: str, kind: str, action_url: str, actor_id: int) -> None:
    from app.modules.employees.models import Employee
    from app.modules.notifications import events

    user_id = db.query(Employee.user_id).filter(Employee.employee_id == employee_code).scalar()
    events.tell_user(
        user_id,
        title=title,
        message=message,
        category="hr",
        notification_type=kind,
        action_url=action_url,
        exclude_user_id=actor_id,
    )
