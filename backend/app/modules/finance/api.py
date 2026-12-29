from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy.orm import Session
from typing import List, Optional
from datetime import date, datetime
from app.db.session import get_db
from app.auth.dependencies import (
    get_current_user,
    get_current_active_user,
    get_user_branch_filter,
    validate_branch_access,
)
from app.auth.models import User
from app.auth.rbac import Permissions, require_permission
from app.utils.csv_export import build_csv_response
from app.common.validators import ensure_date_range
from . import schemas, service, models


def _enforce_branch_scope(
    branch_code: Optional[str],
    user_branches: Optional[List[str]],
) -> Optional[str]:
    """
    Enforce branch scoping on a single-branch filter.
    If user_branches is None (superuser) → pass through the optional branch_code.
    If user_branches is set → restrict to that list; if branch_code was requested but
    not in the list, raise 403.  If no branch_code requested, we return None so the
    service returns data for ALL of the user's branches (see _scoped_branch_codes).
    """
    if user_branches is None:
        return branch_code  # superuser – no restriction
    if branch_code:
        if branch_code not in user_branches:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied to branch: {branch_code}",
            )
        return branch_code
    return None  # no specific branch requested; _scoped_branch_codes will enforce


def _scoped_branch_codes(
    user_branches: Optional[List[str]],
) -> Optional[List[str]]:
    """Return branch list suitable for service .in_() filtering."""
    return user_branches  # None for superusers, list for regular users


def _invoice_branch_guard(db: Session, user: User, fk: str, payment_id: int, label: str) -> None:
    """Card / credit payments carry no branch: they belong to their sales
    invoice's branch. Another branch's payment reads as not found."""
    from app.modules.sales.models import Invoice

    branch = db.query(Invoice.branch_code).filter(getattr(Invoice, fk) == payment_id).limit(1).scalar()
    if branch is None and fk == "card_payment_id":   # entered by hand: it names its invoice instead
        branch = db.query(Invoice.branch_code).join(models.CardPayments, models.CardPayments.invoice_no == Invoice.invoice_no).filter(
            models.CardPayments.id == payment_id).limit(1).scalar()
    if branch and not validate_branch_access(user, branch):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{label} with id {payment_id} not found")


router = APIRouter(prefix="/finance", tags=["finance"])

# =============================================================================
# BANK DEPOSITS
# =============================================================================

@router.post("/bank-deposits", response_model=schemas.BankDeposit, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_permission(*Permissions.BANK_DEPOSIT_CREATE))])
def create_bank_deposit(
    deposit: schemas.BankDepositCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    if deposit.branch_code and not validate_branch_access(current_user, deposit.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {deposit.branch_code}")
    deposit_service = service.BankDepositService(db)
    created = deposit_service.create_deposit(deposit, created_by=current_user.id)
    from app.modules.notifications import events
    events.tell_branch(
        created.branch_code,
        title="Bank deposit recorded",
        message=f"Rs. {created.deposits_amount} deposited ({created.bank_name or 'bank'}).",
        category="finance",
        notification_type="info",
        action_url="/finance/customer-payment-methods/bank-deposits",
        exclude_user_id=current_user.id,
    )
    return created

# Before /{id}: FastAPI matches in order and would read "export-csv" as an id.
@router.get("/bank-deposits/export-csv", summary="Export Bank Deposits to CSV", dependencies=[Depends(require_permission(*Permissions.BANK_DEPOSIT_VIEW))])
def export_bank_deposits_csv(
    branch_code: Optional[str] = None,
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    """Export bank deposits to CSV."""
    scoped_branch = _enforce_branch_scope(branch_code, user_branches)
    scoped_codes = _scoped_branch_codes(user_branches)
    query = db.query(models.BankDeposits)
    if scoped_branch:
        query = query.filter(models.BankDeposits.branch_code == scoped_branch)
    elif scoped_codes:
        query = query.filter(models.BankDeposits.branch_code.in_(scoped_codes))
    query = query.order_by(models.BankDeposits.created_date.desc())
    rows = query.limit(100000).all()
    return build_csv_response(
        filename="bank_deposits",
        headers=["Deposit No", "Date", "Amount", "Bank", "Reference", "Verified", "Branch"],
        rows=[
            [r.id, r.created_date, r.deposits_amount, r.bank_name, r.invoice_no, r.verified, r.branch_code]
            for r in rows
        ],
    )

@router.get("/bank-deposits/{deposit_id}", response_model=schemas.BankDeposit, dependencies=[Depends(require_permission(*Permissions.BANK_DEPOSIT_VIEW))])
def get_bank_deposit(
    deposit_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    deposit_service = service.BankDepositService(db)
    deposit = deposit_service.get_deposit(deposit_id)
    if deposit.branch_code and not validate_branch_access(current_user, deposit.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {deposit.branch_code}")
    return deposit

@router.get("/bank-deposits", response_model=List[schemas.BankDeposit], dependencies=[Depends(require_permission(*Permissions.BANK_DEPOSIT_VIEW))])
def list_bank_deposits(
    branch_code: Optional[str] = None,
    verified: Optional[bool] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    scoped_branch = _enforce_branch_scope(branch_code, user_branches)
    deposit_service = service.BankDepositService(db)
    filters = schemas.PaymentListFilter(
        branch_code=scoped_branch,
        branch_codes=_scoped_branch_codes(user_branches),
        verified=verified,
        date_from=date_from,
        date_to=date_to,
        skip=skip,
        limit=limit
    )
    return deposit_service.list_deposits(filters)

@router.patch("/bank-deposits/{deposit_id}/verify", response_model=schemas.BankDeposit, dependencies=[Depends(require_permission(*Permissions.BANK_TRANSFER_VERIFY_APPROVE))])
def verify_bank_deposit(
    deposit_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    deposit_service = service.BankDepositService(db)
    existing = deposit_service.get_deposit(deposit_id)
    if existing.branch_code and not validate_branch_access(current_user, existing.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {existing.branch_code}")
    # Maker-checker for everyone but a system administrator (superuser).
    verified = deposit_service.verify_deposit(
        deposit_id, user_id=current_user.id, maker_checker=not current_user.is_superuser,
    )
    from app.modules.notifications import events
    events.tell_user(
        getattr(verified, "created_by", None) or getattr(verified, "user_id", None),
        title="Bank deposit verified",
        message=f"Bank deposit of Rs. {verified.deposits_amount} was verified.",
        category="finance",
        notification_type="success",
        action_url="/finance/customer-payment-methods/bank-deposits",
        exclude_user_id=current_user.id,
    )
    return verified

# =============================================================================
# CARD PAYMENTS
# =============================================================================

@router.post("/card-payments", response_model=schemas.CardPayment, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_permission(*Permissions.CARD_PAYMENT_CREATE))])
def create_card_payment(
    payment: schemas.CardPaymentCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    # Card payments carry no branch_code (not on the schema or the model), so
    # there is no branch to validate here — attempting to read payment.branch_code
    # previously raised AttributeError on every create.
    if payment.invoice_no:
        from app.modules.sales.models import Invoice
        invoice = db.query(Invoice.branch_code).filter(Invoice.invoice_no == payment.invoice_no).first()
        if invoice is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Invoice {payment.invoice_no} not found")
        if not validate_branch_access(current_user, invoice.branch_code):
            raise HTTPException(status_code=403, detail=f"Access denied to branch: {invoice.branch_code}")
    payment_service = service.CardPaymentService(db)
    created = payment_service.create_payment(payment, created_by=current_user.id)
    if payment.invoice_no:
        from app.modules.notifications import events
        from app.modules.sales.models import Invoice
        branch = db.query(Invoice.branch_code).filter(Invoice.invoice_no == payment.invoice_no).scalar()
        events.tell_branch(
            branch,
            title="Card payment recorded",
            message=f"Rs. {created.amount} by card for {payment.invoice_no}.",
            category="finance",
            notification_type="info",
            action_url="/finance/customer-payment-methods/card-payments",
            exclude_user_id=current_user.id,
        )
    return created

@router.get("/card-payments/{payment_id}", response_model=schemas.CardPayment, dependencies=[Depends(require_permission(*Permissions.CARD_PAYMENT_VIEW))])
def get_card_payment(
    payment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    payment_service = service.CardPaymentService(db)
    payment = payment_service.get_payment(payment_id)
    _invoice_branch_guard(db, current_user, "card_payment_id", payment_id, "Card payment")
    return payment

@router.get("/card-payments", response_model=List[schemas.CardPayment], dependencies=[Depends(require_permission(*Permissions.CARD_PAYMENT_VIEW))])
def list_card_payments(
    branch_code: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    scoped_branch = _enforce_branch_scope(branch_code, user_branches)
    payment_service = service.CardPaymentService(db)
    filters = schemas.PaymentListFilter(
        branch_code=scoped_branch,
        branch_codes=_scoped_branch_codes(user_branches),
        date_from=date_from,
        date_to=date_to,
        skip=skip,
        limit=limit
    )
    return payment_service.list_payments(filters)

# =============================================================================
# CHEQUE PAYMENTS
# =============================================================================

@router.post("/cheque-payments", response_model=schemas.ChequePayment, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_permission(*Permissions.CHEQUE_PAYMENT_CREATE))])
def create_cheque_payment(
    payment: schemas.ChequePaymentCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    if payment.branch_code and not validate_branch_access(current_user, payment.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {payment.branch_code}")
    payment_service = service.ChequePaymentService(db)
    created = payment_service.create_payment(payment, created_by=current_user.id)
    from app.modules.notifications import events
    events.tell_branch(
        created.branch_code,
        title="Cheque received",
        message=f"Cheque {created.cheque_number} for Rs. {created.amount} was recorded.",
        category="finance",
        notification_type="info",
        action_url="/finance/customer-payment-methods/cheque-payments",
        exclude_user_id=current_user.id,
    )
    return created

@router.get("/cheque-payments/{payment_id}", response_model=schemas.ChequePayment, dependencies=[Depends(require_permission(*Permissions.CHEQUE_PAYMENT_VIEW))])
def get_cheque_payment(
    payment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    payment_service = service.ChequePaymentService(db)
    payment = payment_service.get_payment(payment_id)
    if payment.branch_code and not validate_branch_access(current_user, payment.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {payment.branch_code}")
    return payment

@router.get("/cheque-payments", response_model=List[schemas.ChequePayment], dependencies=[Depends(require_permission(*Permissions.CHEQUE_PAYMENT_VIEW))])
def list_cheque_payments(
    branch_code: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    scoped_branch = _enforce_branch_scope(branch_code, user_branches)
    payment_service = service.ChequePaymentService(db)
    filters = schemas.PaymentListFilter(
        branch_code=scoped_branch,
        branch_codes=_scoped_branch_codes(user_branches),
        date_from=date_from,
        date_to=date_to,
        skip=skip,
        limit=limit
    )
    return payment_service.list_payments(filters)

# =============================================================================
# CREDIT PAYMENTS
# =============================================================================

@router.get("/credit-payments/{payment_id}", response_model=schemas.CreditPaymentResponse, dependencies=[Depends(require_permission(*Permissions.CREDIT_PAYMENT_VIEW))])
def get_credit_payment(
    payment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    payment_service = service.CreditPaymentService(db)
    payment = payment_service.get_payment(payment_id)
    _invoice_branch_guard(db, current_user, "credit_payment_id", payment_id, "Credit payment")
    return payment

@router.get("/credit-payments", response_model=List[schemas.CreditPaymentResponse], dependencies=[Depends(require_permission(*Permissions.CREDIT_PAYMENT_VIEW))])
def list_credit_payments(
    branch_code: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    scoped_branch = _enforce_branch_scope(branch_code, user_branches)
    payment_service = service.CreditPaymentService(db)
    filters = schemas.PaymentListFilter(
        branch_code=scoped_branch,
        branch_codes=_scoped_branch_codes(user_branches),
        date_from=date_from,
        date_to=date_to,
        skip=skip,
        limit=limit
    )
    return payment_service.list_payments(filters)


# =============================================================================
# CASH PAYMENTS
# =============================================================================

@router.get("/cash-payments/{payment_id}", response_model=schemas.CashPaymentResponse, dependencies=[Depends(require_permission(*Permissions.CASH_PAYMENT_VIEW))])
def get_cash_payment(
    payment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    payment_service = service.CashPaymentService(db)
    payment = payment_service.get_payment(payment_id)
    if payment.branch_code and not validate_branch_access(current_user, payment.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {payment.branch_code}")
    return payment

@router.get("/cash-payments", response_model=List[schemas.CashPaymentResponse], dependencies=[Depends(require_permission(*Permissions.CASH_PAYMENT_VIEW))])
def list_cash_payments(
    branch_code: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    scoped_branch = _enforce_branch_scope(branch_code, user_branches)
    payment_service = service.CashPaymentService(db)
    filters = schemas.PaymentListFilter(
        branch_code=scoped_branch,
        branch_codes=_scoped_branch_codes(user_branches),
        date_from=date_from,
        date_to=date_to,
        skip=skip,
        limit=limit
    )
    return payment_service.list_payments(filters)


# =============================================================================
# EXPENSES
# =============================================================================

@router.post("/expenses", response_model=schemas.Expense, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_permission(*Permissions.EXPENSE_CREATE))])
def create_expense(
    expense: schemas.ExpenseCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    if expense.branch_code and not validate_branch_access(current_user, expense.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {expense.branch_code}")
    return service.ExpenseService(db).create_expense(expense, submitted_by=current_user.id)

# Before /{id}: FastAPI matches in order and would read "export-csv" as an id.
@router.get("/expenses/export-csv", summary="Export Expenses to CSV", dependencies=[Depends(require_permission(*Permissions.EXPENSE_VIEW))])
def export_expenses_csv(
    branch_code: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    """Export expenses to CSV."""
    scoped_branch = _enforce_branch_scope(branch_code, user_branches)
    scoped_codes = _scoped_branch_codes(user_branches)
    query = db.query(models.Expenses)
    if scoped_branch:
        query = query.filter(models.Expenses.branch_code == scoped_branch)
    elif scoped_codes:
        query = query.filter(models.Expenses.branch_code.in_(scoped_codes))
    if date_from:
        query = query.filter(models.Expenses.created_date >= date_from)
    if date_to:
        query = query.filter(models.Expenses.created_date <= date_to)
    query = query.order_by(models.Expenses.created_date.desc())
    rows = query.limit(100000).all()
    return build_csv_response(
        filename="expenses",
        headers=["Expense No", "Category", "Amount", "Method", "Status", "Date", "Remarks", "Branch"],
        rows=[
            [r.expenses_no, r.expense_category, r.expense_amount, r.expenses_method, r.status, r.created_date, r.remarks, r.branch_code]
            for r in rows
        ],
    )

@router.put("/expenses/{expense_id}", response_model=schemas.Expense, dependencies=[Depends(require_permission(*Permissions.EXPENSE_UPDATE))])
def update_expense(
    expense_id: int,
    data: schemas.ExpenseUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    expense_service = service.ExpenseService(db)
    expense = expense_service.get_expense(expense_id)
    if expense.branch_code and not validate_branch_access(current_user, expense.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {expense.branch_code}")
    return expense_service.update_expense(expense_id, data, updated_by=current_user.id)

@router.get("/expenses/{expense_id}", response_model=schemas.Expense, dependencies=[Depends(require_permission(*Permissions.EXPENSE_VIEW))])
def get_expense(
    expense_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    expense = service.ExpenseService(db).get_expense(expense_id)
    if expense.branch_code and not validate_branch_access(current_user, expense.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {expense.branch_code}")
    if expense.status in ("paid", "recorded"):
        from app.modules.finance.purchase_expense_payroll_gl import PurchaseExpensePayrollGL
        expense.posted_to_accounts = bool(PurchaseExpensePayrollGL(db).expense_posted_accounts(expense))
    return expense

@router.get("/expenses", dependencies=[Depends(require_permission(*Permissions.EXPENSE_VIEW))])
def list_expenses(
    branch_code: Optional[str] = None,
    status_filter: Optional[str] = Query(None, alias="status"),
    expense_category: Optional[str] = None,
    payment_status: Optional[str] = None,
    search: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    scoped_branch = _enforce_branch_scope(branch_code, user_branches)
    return service.ExpenseService(db).list_expenses(schemas.ExpenseListFilter(
        branch_code=scoped_branch, branch_codes=_scoped_branch_codes(user_branches),
        status=status_filter, expense_category=expense_category,
        payment_status=payment_status, search=search,
        date_from=date_from,
        date_to=date_to,
        skip=skip, limit=limit,
    ))

@router.delete("/expenses/{expense_id}", dependencies=[Depends(require_permission(*Permissions.EXPENSE_DELETE))])
def delete_expense(
    expense_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    svc = service.ExpenseService(db)
    _expense = svc.get_expense(expense_id)
    if _expense.branch_code and not validate_branch_access(current_user, _expense.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {_expense.branch_code}")
    svc.delete_expense(expense_id, deleted_by=current_user.id)
    return {"message": "Expense deleted successfully"}

@router.post("/expenses/{expense_id}/submit", response_model=schemas.Expense, dependencies=[Depends(require_permission(*Permissions.EXPENSE_UPDATE))])
def submit_expense(
    expense_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    svc = service.ExpenseService(db)
    _expense = svc.get_expense(expense_id)
    if _expense.branch_code and not validate_branch_access(current_user, _expense.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {_expense.branch_code}")
    submitted = svc.submit_expense(expense_id, submitted_by=current_user.id)
    from app.auth.rbac import Permissions
    from app.modules.notifications import events
    events.tell_approvers(
        submitted.branch_code,
        *Permissions.EXPENSE_APPROVAL_APPROVE,
        title="Expense submitted",
        message=f"{submitted.expenses_no} for Rs. {submitted.expense_amount} is waiting for approval.",
        category="finance",
        action_url="/finance/approvals/expense-approvals",
        exclude_user_id=current_user.id,
    )
    return submitted

@router.post("/expenses/{expense_id}/approve", response_model=schemas.Expense, dependencies=[Depends(require_permission(*Permissions.EXPENSE_APPROVAL_APPROVE))])
def approve_expense(
    expense_id: int,
    data: schemas.ExpenseApproval = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    svc = service.ExpenseService(db)
    _expense = svc.get_expense(expense_id)
    if _expense.branch_code and not validate_branch_access(current_user, _expense.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {_expense.branch_code}")
    # Maker-checker for everyone but a system administrator (superuser).
    approved = svc.approve_expense(
        expense_id, approved_by=current_user.id, remarks=data.remarks if data else None,
        maker_checker=not current_user.is_superuser,
    )
    from app.modules.notifications import events
    events.tell_user(
        approved.submitted_by,
        title="Expense approved",
        message=f"{approved.expenses_no} was approved.",
        category="finance",
        notification_type="success",
        action_url="/finance/expenses",
        exclude_user_id=current_user.id,
    )
    return approved

@router.post("/expenses/{expense_id}/reject", response_model=schemas.Expense, dependencies=[Depends(require_permission(*Permissions.EXPENSE_APPROVAL_APPROVE))])
def reject_expense(
    expense_id: int,
    data: schemas.ExpenseReject,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    svc = service.ExpenseService(db)
    _expense = svc.get_expense(expense_id)
    if _expense.branch_code and not validate_branch_access(current_user, _expense.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {_expense.branch_code}")
    rejected = svc.reject_expense(expense_id, rejected_by=current_user.id, rejection_reason=data.rejection_reason)
    from app.modules.notifications import events
    events.tell_user(
        rejected.submitted_by,
        title="Expense rejected",
        message=f"{rejected.expenses_no} was rejected: {data.rejection_reason}",
        category="finance",
        notification_type="error",
        action_url="/finance/expenses",
        exclude_user_id=current_user.id,
    )
    return rejected

@router.post("/expenses/{expense_id}/process-payment", response_model=schemas.Expense, dependencies=[Depends(require_permission(*Permissions.EXPENSE_UPDATE))])
def process_expense_payment(
    expense_id: int,
    data: schemas.ExpensePayment,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    svc = service.ExpenseService(db)
    _expense = svc.get_expense(expense_id)
    if _expense.branch_code and not validate_branch_access(current_user, _expense.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {_expense.branch_code}")
    paid = svc.process_payment(expense_id, data, processed_by=current_user.id)
    from app.modules.notifications import events
    events.tell_user(
        paid.submitted_by,
        title="Expense paid",
        message=f"{paid.expenses_no} was paid.",
        category="finance",
        notification_type="success",
        action_url="/finance/expenses",
        exclude_user_id=current_user.id,
    )
    events.tell_branch(
        paid.branch_code,
        title="Expense paid",
        message=f"{paid.expenses_no} for Rs. {paid.expense_amount} was paid.",
        category="finance",
        notification_type="success",
        action_url="/finance/expenses",
        exclude_user_id=current_user.id,
    )
    return paid

@router.post("/expenses/{expense_id}/record", response_model=schemas.Expense, dependencies=[Depends(require_permission(*Permissions.EXPENSE_UPDATE))])
def record_expense(
    expense_id: int,
    data: schemas.ExpenseRecord,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    svc = service.ExpenseService(db)
    _expense = svc.get_expense(expense_id)
    if _expense.branch_code and not validate_branch_access(current_user, _expense.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {_expense.branch_code}")
    recorded = svc.record_expense(expense_id, data, user_id=current_user.id)
    from app.modules.notifications import events
    events.tell_branch(
        recorded.branch_code,
        title="Expense recorded",
        message=f"{recorded.expenses_no} for Rs. {recorded.expense_amount} was recorded.",
        category="finance",
        action_url="/finance/expenses",
        exclude_user_id=current_user.id,
    )
    return recorded

# =============================================================================
# ADVANCE PAYMENTS
# =============================================================================

@router.post("/advance-payments", response_model=schemas.CustomerAdvancePayment, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_permission(*Permissions.CUSTOMER_ADVANCE_CREATE))])
def create_advance_payment(
    advance: schemas.CustomerAdvancePaymentCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    if advance.branch_code and not validate_branch_access(current_user, advance.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {advance.branch_code}")
    advance_service = service.CustomerAdvancePaymentService(db)
    created = advance_service.create_advance_payment(advance, user_id=current_user.id)
    from app.modules.notifications import events
    events.tell_branch(
        created.branch_code,
        title="Customer advance received",
        message=f"Advance {created.advance_payments_no} for Rs. {created.payment_amount} was recorded.",
        category="finance",
        notification_type="success",
        action_url="/finance/advance-payments/customer",
        exclude_user_id=current_user.id,
    )
    return created

@router.get("/advance-payments/{advance_id}", response_model=schemas.CustomerAdvancePayment, dependencies=[Depends(require_permission(*Permissions.CUSTOMER_ADVANCE_VIEW))])
def get_advance_payment(
    advance_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    advance_service = service.CustomerAdvancePaymentService(db)
    advance = advance_service.get_advance_payment(advance_id)
    if advance.branch_code and not validate_branch_access(current_user, advance.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {advance.branch_code}")
    return advance

@router.get("/customers/{customer_id}/advance-payments", response_model=List[schemas.CustomerAdvancePayment], dependencies=[Depends(require_permission(*Permissions.CUSTOMER_ADVANCE_VIEW))])
def get_customer_advances(
    customer_id: int,
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    advance_service = service.CustomerAdvancePaymentService(db)
    return advance_service.get_customer_advances(customer_id, branch_codes=user_branches)

@router.get("/advance-payments", response_model=List[schemas.CustomerAdvancePayment], dependencies=[Depends(require_permission(*Permissions.CUSTOMER_ADVANCE_VIEW))])
def list_all_advance_payments(
    branch_code: Optional[str] = None,
    customer_id: Optional[int] = None,
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    """List all advance payments with optional branch and customer filters"""
    scoped_branch = _enforce_branch_scope(branch_code, user_branches)
    advance_service = service.CustomerAdvancePaymentService(db)
    return advance_service.list_all_advances(
        branch_code=scoped_branch,
        branch_codes=_scoped_branch_codes(user_branches),
        customer_id=customer_id,
    )

# =============================================================================
# CREDIT NOTES
# =============================================================================

@router.post("/credit-notes", response_model=schemas.CustomerCreditNote, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_permission(*Permissions.CREDIT_NOTE_CREATE))])
def create_credit_note(
    credit_note: schemas.CustomerCreditNoteCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    if credit_note.invoice_no:
        from app.modules.sales.models import Invoice
        branch = db.query(Invoice.branch_code).filter(Invoice.invoice_no == credit_note.invoice_no).scalar()
        if branch and not validate_branch_access(current_user, branch):
            raise HTTPException(status_code=403, detail=f"Access denied to branch: {branch}")
    credit_note_service = service.CustomerCreditNoteService(db)
    created = credit_note_service.create_credit_note(credit_note, user_id=current_user.id)
    if credit_note.invoice_no:
        from app.modules.notifications import events
        from app.modules.sales.models import Invoice
        branch = db.query(Invoice.branch_code).filter(Invoice.invoice_no == credit_note.invoice_no).scalar()
        events.tell_branch(
            branch,
            title="Credit note issued",
            message=f"Credit note of Rs. {created.amount} for {credit_note.invoice_no}.",
            category="finance",
            notification_type="warning",
            action_url="/finance/customer-payment-methods/credit-notes",
            exclude_user_id=current_user.id,
        )
    return created

@router.get("/credit-notes/{credit_note_id}", response_model=schemas.CustomerCreditNote, dependencies=[Depends(require_permission(*Permissions.CREDIT_NOTE_VIEW))])
def get_credit_note(
    credit_note_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    credit_note_service = service.CustomerCreditNoteService(db)
    note = credit_note_service.get_credit_note(credit_note_id)
    branch = credit_note_service.branch_of(note)
    if branch and not validate_branch_access(current_user, branch):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Credit note with id {credit_note_id} not found")
    return note

@router.get("/customers/{customer_id}/credit-notes", response_model=List[schemas.CustomerCreditNote], dependencies=[Depends(require_permission(*Permissions.CREDIT_NOTE_VIEW))])
def get_customer_credit_notes(
    customer_id: int,
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    """Get all credit notes for a customer"""
    credit_note_service = service.CustomerCreditNoteService(db)
    return credit_note_service.get_customer_credit_notes(customer_id, branch_codes=user_branches)

@router.get("/credit-notes", response_model=List[schemas.CustomerCreditNote], dependencies=[Depends(require_permission(*Permissions.CREDIT_NOTE_VIEW))])
def list_all_credit_notes(
    customer_id: Optional[int] = None,
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    """List all credit notes with optional customer filter"""
    credit_note_service = service.CustomerCreditNoteService(db)
    return credit_note_service.list_all_credit_notes(customer_id=customer_id, branch_codes=user_branches)

@router.get("/customers/{customer_id}/credit-balance", dependencies=[Depends(require_permission(*Permissions.CREDIT_NOTE_VIEW))])
def get_customer_credit_balance(
    customer_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Get customer's available credit note balance"""
    credit_note_service = service.CustomerCreditNoteService(db)
    available_balance = credit_note_service.get_customer_credit_balance(customer_id)
    return {"customer_id": customer_id, "available_credit_balance": available_balance}


# =============================================================================
# CASHBOOK ENDPOINTS
# =============================================================================

@router.get("/cashbook", response_model=schemas.CashbookReport, dependencies=[Depends(require_permission(*Permissions.CASHBOOK_VIEW))])
def get_cashbook(
    branch_code: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    entry_type: Optional[str] = None,
    payment_method: Optional[str] = None,
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    """
    Get cashbook report with all cash movements.
    
    Money IN sources:
    - Invoice receipts (cash, cards, bank transfer, cheque)
    - Customer credit settlements (late payments)
    - Customer advance payments
    
    Money OUT sources:
    - Supplier credit settlement payments
    - Expenses
    - Bank deposits (transfers to bank)
    """
    ensure_date_range(date_from, date_to)
    scoped_branch = _enforce_branch_scope(branch_code, user_branches)
    cashbook_service = service.CashbookService(db)
    
    filters = schemas.CashbookFilter(
        branch_code=scoped_branch,
        branch_codes=_scoped_branch_codes(user_branches),
        date_from=date_from,
        date_to=date_to,
        entry_type=entry_type,
        payment_method=payment_method
    )
    
    return cashbook_service.get_cashbook_report(filters)


@router.get("/cashbook/summary", response_model=schemas.CashbookSummary, dependencies=[Depends(require_permission(*Permissions.CASHBOOK_VIEW))])
def get_cashbook_summary(
    branch_code: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    """Get cashbook summary statistics only (without full entry list)"""
    ensure_date_range(date_from, date_to)
    scoped_branch = _enforce_branch_scope(branch_code, user_branches)
    cashbook_service = service.CashbookService(db)
    
    filters = schemas.CashbookFilter(
        branch_code=scoped_branch,
        branch_codes=_scoped_branch_codes(user_branches),
        date_from=date_from,
        date_to=date_to
    )
    
    report = cashbook_service.get_cashbook_report(filters)
    return report.summary


# =============================================================================
# PETTY CASH ENDPOINTS (Scenario 25)
# =============================================================================

def _ensure_petty_cash_branch(db: Session, user: User, fund_id: int) -> None:
    """403 when the fund belongs to a branch the user is not assigned to. A missing fund
    falls through so the service raises its usual 404."""
    row = db.query(models.PettyCash.branch_code).filter(models.PettyCash.id == fund_id).first()
    if row and row.branch_code and not validate_branch_access(user, row.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {row.branch_code}")


@router.post("/petty-cash/funds", response_model=schemas.PettyCashFundResponse, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_permission(*Permissions.CASHBOOK_CREATE))])
def open_petty_cash_fund(
    data: schemas.PettyCashFundCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Step 1: Open a new petty cash fund at a branch"""
    if data.branch_code and not validate_branch_access(current_user, data.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {data.branch_code}")
    data.opened_by = current_user.id  # never trust a user id sent by the client
    opened = service.PettyCashService(db).open_fund(data, user_id=current_user.id)
    _notify_branch(opened.branch_code, current_user.id, "Petty cash fund opened", f"Fund {opened.petty_cash_no} was opened with Rs. {opened.opening_balance}.", "/finance/petty-cash")
    return opened


@router.get("/petty-cash/funds", response_model=List[schemas.PettyCashFundResponse], dependencies=[Depends(require_permission(*Permissions.CASHBOOK_VIEW))])
def list_petty_cash_funds(
    branch_code: Optional[str] = None,
    status_filter: Optional[str] = Query(None, alias="status"),
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    """List all petty cash funds with filters"""
    scoped_branch = _enforce_branch_scope(branch_code, user_branches)
    filters = schemas.PettyCashListFilter(
        branch_code=scoped_branch,
        branch_codes=_scoped_branch_codes(user_branches),
        status=status_filter,
        date_from=date_from,
        date_to=date_to,
        skip=skip,
        limit=limit,
    )
    return service.PettyCashService(db).list_funds(filters)


@router.get("/petty-cash/funds/{fund_id}", response_model=schemas.PettyCashFundResponse, dependencies=[Depends(require_permission(*Permissions.CASHBOOK_VIEW))])
def get_petty_cash_fund(
    fund_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Get a petty cash fund by ID"""
    fund = service.PettyCashService(db).get_fund(fund_id)
    if fund.branch_code and not validate_branch_access(current_user, fund.branch_code):
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {fund.branch_code}")
    return fund


@router.get("/petty-cash/funds/{fund_id}/details", response_model=schemas.PettyCashFundWithTransactions, dependencies=[Depends(require_permission(*Permissions.CASHBOOK_VIEW))])
def get_petty_cash_fund_details(
    fund_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Get a petty cash fund with all its transactions"""
    _ensure_petty_cash_branch(db, current_user, fund_id)
    return service.PettyCashService(db).get_fund_with_transactions(fund_id)


@router.get("/petty-cash/funds/{fund_id}/summary", response_model=schemas.PettyCashSummary, dependencies=[Depends(require_permission(*Permissions.CASHBOOK_VIEW))])
def get_petty_cash_fund_summary(
    fund_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Get summary statistics for a petty cash fund"""
    _ensure_petty_cash_branch(db, current_user, fund_id)
    return service.PettyCashService(db).get_fund_summary(fund_id)


@router.post("/petty-cash/expenses", response_model=schemas.PettyCashTransactionResponse, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_permission(*Permissions.CASHBOOK_CREATE))])
def record_petty_cash_expense(
    data: schemas.PettyCashExpenseCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Step 2: Record a petty cash expense (deducts from fund)"""
    _ensure_petty_cash_branch(db, current_user, data.petty_cash_id)
    data.recorded_by = current_user.id  # never trust a user id sent by the client
    recorded = service.PettyCashService(db).record_expense(data, user_id=current_user.id)
    _notify_petty(db, data.petty_cash_id, current_user.id, "Petty cash expense", f"Rs. {recorded.amount} was paid from petty cash ({recorded.transaction_no}).")
    return recorded


@router.post("/petty-cash/replenishments", response_model=schemas.PettyCashTransactionResponse, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_permission(*Permissions.CASHBOOK_CREATE))])
def replenish_petty_cash(
    data: schemas.PettyCashReplenishCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Step 3: Replenish a petty cash fund (adds to fund)"""
    _ensure_petty_cash_branch(db, current_user, data.petty_cash_id)
    data.recorded_by = current_user.id  # never trust a user id sent by the client
    data.approved_by = current_user.id
    topped = service.PettyCashService(db).replenish_fund(data, user_id=current_user.id)
    _notify_petty(db, data.petty_cash_id, current_user.id, "Petty cash replenished", f"Rs. {topped.amount} was added to petty cash ({topped.transaction_no}).", "success")
    return topped


@router.post("/petty-cash/funds/{fund_id}/reconcile", response_model=schemas.PettyCashReconcileResponse, dependencies=[Depends(require_permission(*Permissions.CASHBOOK_UPDATE))])
def reconcile_petty_cash(
    fund_id: int,
    data: schemas.PettyCashReconcileRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Step 4: Close and reconcile a petty cash fund"""
    _ensure_petty_cash_branch(db, current_user, fund_id)
    data.closed_by = current_user.id  # never trust a user id sent by the client
    closed = service.PettyCashService(db).reconcile_and_close(fund_id, data, user_id=current_user.id)
    _notify_petty(db, fund_id, current_user.id, "Petty cash reconciled", "The petty cash fund was closed.", "success")
    return closed


@router.get("/petty-cash/funds/{fund_id}/transactions", response_model=List[schemas.PettyCashTransactionResponse], dependencies=[Depends(require_permission(*Permissions.CASHBOOK_VIEW))])
def list_petty_cash_transactions(
    fund_id: int,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100000),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """List all transactions for a petty cash fund"""
    _ensure_petty_cash_branch(db, current_user, fund_id)
    return service.PettyCashService(db).list_transactions(fund_id, skip, limit)


# =============================================================================
# CSV EXPORT ENDPOINTS
# =============================================================================

@router.get("/cashbook/export-csv", summary="Export Cashbook to CSV", dependencies=[Depends(require_permission(*Permissions.CASHBOOK_VIEW))])
def export_cashbook_csv(
    branch_code: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    db: Session = Depends(get_db),
    user_branches: Optional[List[str]] = Depends(get_user_branch_filter),
):
    """Export cashbook entries to CSV."""
    ensure_date_range(date_from, date_to)
    scoped_branch = _enforce_branch_scope(branch_code, user_branches)
    cashbook_svc = service.CashbookService(db)
    filters = schemas.CashbookFilter(
        branch_code=scoped_branch,
        branch_codes=_scoped_branch_codes(user_branches),
        date_from=date_from,
        date_to=date_to,
    )
    report = cashbook_svc.get_cashbook_report(filters)
    return build_csv_response(
        filename="cashbook",
        headers=["Date", "Type", "Reference", "Description", "Party", "Payment Method", "Money In", "Money Out", "Balance", "Branch"],
        rows=[
            [e.transaction_date, e.entry_type, e.reference_no, e.description, e.party_name, e.payment_method, e.money_in, e.money_out, e.running_balance, e.branch_code]
            for e in report.entries
        ],
    )


def _notify_branch(branch_code, actor_id, title, message, action_url, kind="info"):
    from app.modules.notifications import events

    events.tell_branch(
        branch_code,
        title=title,
        message=message,
        category="finance",
        notification_type=kind,
        action_url=action_url,
        exclude_user_id=actor_id,
    )


def _notify_petty(db, fund_id, actor_id, title, message, kind="info"):
    branch = db.query(models.PettyCash.branch_code).filter(models.PettyCash.id == fund_id).scalar()
    _notify_branch(branch, actor_id, title, message, "/finance/petty-cash", kind)
