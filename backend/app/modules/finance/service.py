from sqlalchemy.orm import Session
from app.common.site import MAIN_SITE
from sqlalchemy import and_, or_, true
from typing import List, Optional
from datetime import date, datetime
from decimal import Decimal
from . import models, schemas, repository
from fastapi import HTTPException, status
from app.core import timezone as tz
from app.common.audit import diff_changes, log_audit
from app.common.enums import ExpenseStatus, PaymentStatus

from app.modules.customers.models import (
    CustomerAdvancePayments,
    CustomerCreditNotes,
)
from app.modules.sales.models import Invoice
from app.modules.finance.guards import changed_by, refuse_repeat, serialize
from app.modules.finance.posting_rules import posting_ref
from app.modules.finance.gl_posting_service import (
    record_gl_commit_failure as _record_gl_commit_failure,
)


# Deposits of money that never sat in Cash on Hand (bank transfers, sale cheques).
_NON_CASH_DEPOSIT_SOURCES = ("Sales Invoice", "Credit Settlement", "Cheque Deposit - Sales Invoice")


def branch_cash_on_hand(db: Session, branch_code: str) -> Optional[Decimal]:
    """GL balance of the branch's Cash on Hand account; None when the account can't be resolved."""
    from app.modules.finance.accounting_models import ChartOfAccounts, GeneralLedger
    from app.modules.finance.posting_rules import resolve_account
    from sqlalchemy import func

    try:
        code = resolve_account(db, "CASH", branch_code=branch_code)
    except Exception:
        return None
    account = db.query(ChartOfAccounts.id).filter(ChartOfAccounts.account_code == code).first()
    if account is None:
        return None
    balance = db.query(
        func.coalesce(func.sum(GeneralLedger.debit_amount), 0)
        - func.coalesce(func.sum(GeneralLedger.credit_amount), 0)
    ).filter(
        GeneralLedger.account_id == account.id,
        # entries posted without a site (opening balances, some journals) are the company's cash too
        or_(GeneralLedger.branch_code == branch_code, GeneralLedger.branch_code.is_(None))
        if branch_code == MAIN_SITE else GeneralLedger.branch_code == branch_code,
    ).scalar()
    return Decimal(str(balance or 0))


def lock_till(db: Session, branch_code: Optional[str]) -> None:
    """Cash leaves a branch's till one movement at a time: each check sees the movement before it."""
    serialize(db, "till", branch_code)


def _in_savepoint(db: Session, post) -> Optional[Exception]:
    """Run a ledger posting inside the caller's transaction. Its failure undoes only the posting (the
    document stands, the posting is retried from Finance) and is returned."""
    savepoint = db.begin_nested()
    try:
        post()
        savepoint.commit()
    except Exception as err:  # noqa: BLE001
        savepoint.rollback()
        return err
    return None


class BankDepositService:
    def __init__(self, db: Session):
        self.repo = repository.BankDepositRepository(db)

    def _check_cash_available(self, branch_code: str, amount: Decimal, exclude_id: Optional[int] = None) -> None:
        """A cash deposit cannot exceed the branch's cash on hand less other cash deposits awaiting verification."""
        db = self.repo.db
        on_hand = branch_cash_on_hand(db, branch_code)
        if on_hand is None:
            return
        pending = db.query(models.BankDeposits).filter(
            models.BankDeposits.branch_code == branch_code,
            models.BankDeposits.verified.isnot(True),
            models.BankDeposits.status == "pending",
            or_(
                models.BankDeposits.payment_for.is_(None),
                models.BankDeposits.payment_for.notin_(_NON_CASH_DEPOSIT_SOURCES),
            ),
        )
        if exclude_id is not None:
            pending = pending.filter(models.BankDeposits.id != exclude_id)
        pending_total = sum((Decimal(str(d.deposits_amount or 0)) for d in pending.all()), Decimal("0"))
        available = on_hand - pending_total
        if Decimal(str(amount)) - available > Decimal("0.005"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Deposit amount exceeds the cash on hand: "
                    f"Rs. {max(available, Decimal('0')):,.2f} available"
                ),
            )
    
    def create_deposit(self, deposit: schemas.BankDepositCreate, created_by: int = None) -> models.BankDeposits:
        from app.common.branch_validation import validate_branch_is_active

        db = self.repo.db
        validate_branch_is_active(db, deposit.branch_code)
        if deposit.payment_for in _NON_CASH_DEPOSIT_SOURCES:
            # Those deposits skip the till check, so only the sale / settlement itself may create one.
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail="Deposits of sales and customer payments are recorded by the sale or the payment itself.")
        refuse_repeat(db, models.BankDeposits, "bank deposit", {
            k: getattr(deposit, k) for k in ("branch_code", "deposits_amount", "bank_name", "remarks", "payment_for", "invoice_no")})
        lock_till(db, deposit.branch_code)
        self._check_cash_available(deposit.branch_code, deposit.deposits_amount)
        return self.repo.create(deposit, created_by=created_by)
    
    def get_deposit(self, deposit_id: int) -> models.BankDeposits:
        deposit = self.repo.get_by_id(deposit_id)
        if not deposit:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Bank deposit with id {deposit_id} not found"
            )
        return deposit
    
    def list_deposits(self, filters: schemas.PaymentListFilter) -> List[models.BankDeposits]:
        return self.repo.get_all(filters)
    
    def verify_deposit(self, deposit_id: int, user_id: int = 0, maker_checker: bool = True) -> models.BankDeposits:
        # Maker-checker: a deposit someone entered by hand is verified by someone else.
        existing = self.repo.get_by_id(deposit_id)
        if existing is not None:
            # Till first, then the cheques, then the deposit: the order a bounced cheque takes its rows in.
            lock_till(self.repo.db, existing.branch_code)
            self.repo.db.query(models.ChequePayments.id).filter(
                models.ChequePayments.bank_deposit_id == deposit_id).order_by(models.ChequePayments.id).with_for_update().all()
        if (maker_checker and existing is not None and not existing.verified and user_id
                and existing.created_by == user_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You cannot verify a bank deposit you entered",
            )
        if (existing is not None and not existing.verified
                and existing.payment_for not in _NON_CASH_DEPOSIT_SOURCES):
            self._check_cash_available(existing.branch_code, existing.deposits_amount, exclude_id=existing.id)
        deposit, newly_verified = self.repo.verify(deposit_id, user_id=user_id, commit=False)
        if not deposit:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Bank deposit with id {deposit_id} not found"
            )

        # Idempotent: if the deposit was already verified, the GL entry was
        # posted on the first verify. Returning here prevents a repeated
        # PATCH /verify from posting the same cash-out to the ledger again.
        if not newly_verified:
            return deposit

        log_audit(
            self.repo.db, user_id=user_id or 0, action="verify",
            entity_type="bank_deposit", entity_id=deposit.id,
            changes={"verified": True},
        )
        from app.modules.finance.cheque_service import mark_deposit_cheques_deposited
        mark_deposit_cheques_deposited(self.repo.db, deposit)

        # ── GL Hook: Post bank deposit to GL ──
        # With the status, in one transaction: the till check reads the ledger, so the next
        # cash movement of the branch must not see the deposit confirmed but not booked.
        from app.modules.finance.purchase_expense_payroll_gl import PurchaseExpensePayrollGL
        e = _in_savepoint(self.repo.db, lambda: PurchaseExpensePayrollGL(self.repo.db).post_bank_deposit_to_gl(deposit, user_id=user_id))
        self.repo.db.commit()
        self.repo.db.refresh(deposit)
        if e is not None:
            import logging
            logging.getLogger(__name__).warning(f"Bank deposit GL posting failed: {e}")
            _record_gl_commit_failure(
                self.repo.db,
                reference_type="BankDeposit",
                reference_id=deposit.id,
                reference_no=deposit.invoice_no,
                transaction_type="Payment",
                entry_date=getattr(deposit, "created_date", None),
                branch_code=deposit.branch_code,
                description=f"Bank deposit GL commit failed (deposit #{deposit.id})",
                error=e,
                user_id=user_id,
            )

        return deposit

class CardPaymentService:
    def __init__(self, db: Session):
        self.repo = repository.CardPaymentRepository(db)
    
    def create_payment(self, payment: schemas.CardPaymentCreate, created_by: int = None) -> models.CardPayments:
        refuse_repeat(self.repo.db, models.CardPayments, "card payment", {
            k: getattr(payment, k) for k in ("card_type", "amount", "ref_number", "invoice_no", "remark")})
        return self.repo.create(payment, created_by=created_by)
    
    def get_payment(self, payment_id: int) -> models.CardPayments:
        payment = self.repo.get_by_id(payment_id)
        if not payment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Card payment with id {payment_id} not found"
            )
        return payment
    
    def list_payments(self, filters: schemas.PaymentListFilter) -> List[models.CardPayments]:
        return self.repo.get_all(filters)

class ChequePaymentService:
    def __init__(self, db: Session):
        self.repo = repository.ChequePaymentRepository(db)
    
    def create_payment(self, payment: schemas.ChequePaymentCreate, created_by: int = None) -> models.ChequePayments:
        from app.common.branch_validation import validate_branch_is_active

        db = self.repo.db
        validate_branch_is_active(db, payment.branch_code)
        if (payment.payment_for or "").strip().lower() in ("sales invoice", "credit settlement"):
            # Bouncing such a cheque charges the invoice again: only the sale / settlement may create one.
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail="Cheques for sales and customer payments are recorded by the sale or the payment itself.")
        # One cheque is one piece of paper: same number, bank and person is the same cheque.
        from sqlalchemy import func
        serialize(db, "cheque", payment.cheque_number.lower())
        same = db.query(models.ChequePayments).filter(
            func.lower(func.btrim(models.ChequePayments.cheque_number)) == payment.cheque_number.lower(),
            func.lower(func.btrim(models.ChequePayments.bank)) == payment.bank.lower(),
            func.lower(func.btrim(models.ChequePayments.from_party)) == payment.from_party.lower(),
            models.ChequePayments.status != "bounced",
        ).first()
        if same:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail=f"Cheque {payment.cheque_number} of {payment.bank} from {payment.from_party} is already recorded.")
        return self.repo.create(payment, created_by=created_by)
    
    def get_payment(self, payment_id: int) -> models.ChequePayments:
        payment = self.repo.get_by_id(payment_id)
        if not payment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Cheque payment with id {payment_id} not found"
            )
        return payment
    
    def list_payments(self, filters: schemas.PaymentListFilter) -> List[models.ChequePayments]:
        return self.repo.get_all(filters)

def branch_cash_available(db: Session, branch_code: str) -> Optional[Decimal]:
    """Cash on hand at the branch less cash deposits still waiting to be verified
    (that money is already on its way to the bank): the same figure a bank
    deposit is checked against. None when the cash account can't be resolved."""
    on_hand = branch_cash_on_hand(db, branch_code)
    if on_hand is None:
        return None
    pending = db.query(models.BankDeposits.deposits_amount).filter(
        models.BankDeposits.branch_code == branch_code,
        models.BankDeposits.verified.isnot(True),
        models.BankDeposits.status == "pending",
        or_(
            models.BankDeposits.payment_for.is_(None),
            models.BankDeposits.payment_for.notin_(_NON_CASH_DEPOSIT_SOURCES),
        ),
    ).all()
    return on_hand - sum((Decimal(str(row[0] or 0)) for row in pending), Decimal("0"))


def _user_name_map(db: Session, user_ids) -> dict:
    from app.auth.models import User

    ids = {u for u in user_ids if u}
    if not ids:
        return {}
    return {
        u.id: (f"{u.first_name or ''} {u.last_name or ''}".strip() or u.username)
        for u in db.query(User).filter(User.id.in_(ids)).all()
    }


class ExpenseService:
    def __init__(self, db: Session):
        self.repo = repository.ExpenseRepository(db)
        self.db = db

    def attach_user_names(self, expenses):
        """Stamp submitted_by_name / approved_by_name on the rows so screens show
        people, not user ids. Accepts one expense or a list; returns the input."""
        rows = expenses if isinstance(expenses, list) else [expenses]
        names = _user_name_map(
            self.db, [i for e in rows if e is not None for i in (e.submitted_by, e.approved_by)]
        )
        for e in rows:
            if e is None:
                continue
            e.submitted_by_name = names.get(e.submitted_by)
            e.approved_by_name = names.get(e.approved_by)
        return expenses

    def create_expense(self, expense: schemas.ExpenseCreate, submitted_by: int = None) -> models.Expenses:
        # ── Validate branch is active ──
        if hasattr(expense, 'branch_code') and expense.branch_code:
            from app.common.branch_validation import validate_branch_is_active
            validate_branch_is_active(self.db, expense.branch_code)
        from app.modules.finance.posting_dates import check_posting_date
        check_posting_date(self.db, getattr(expense, "expense_date", None), "Expense date")
        self._check_expense_account(getattr(expense, "account_code", None))
        refuse_repeat(self.db, models.Expenses, "expense", {
            **{k: getattr(expense, k) for k in ("branch_code", "expense_category", "expense_amount", "vendor_name", "description",
                                                "receipt_number", "bill_reference", "remarks")},
            "expense_date": expense.expense_date or tz.today()})
        self._check_same_bill(expense.vendor_name, expense.receipt_number, expense.expense_amount)

        return self.attach_user_names(self.repo.create(expense, submitted_by=submitted_by))

    def _check_same_bill(self, vendor: Optional[str], receipt: Optional[str], amount, exclude_id: Optional[int] = None) -> None:
        """A vendor's bill is paid once: same vendor, bill number and amount is the same bill."""
        if not (vendor and receipt):
            return
        from sqlalchemy import func
        serialize(self.db, "bill", receipt.strip().lower())
        same = self.db.query(models.Expenses.expenses_no).filter(
            func.lower(func.btrim(models.Expenses.vendor_name)) == vendor.strip().lower(),
            func.lower(func.btrim(models.Expenses.receipt_number)) == receipt.strip().lower(),
            models.Expenses.expense_amount == amount,
            models.Expenses.status != ExpenseStatus.REJECTED,
            models.Expenses.id != (exclude_id or 0),
        ).first()
        if same:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail=f"Bill {receipt} of {vendor} is already entered on {same[0]}.")

    def _locked(self, expense_id: int) -> models.Expenses:
        expense = self.db.query(models.Expenses).filter(models.Expenses.id == expense_id).with_for_update().first()
        if not expense:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Expense with id {expense_id} not found")
        return expense

    def _check_expense_account(self, code: Optional[str]) -> None:
        """Paying an expense posts Dr <account>: it must be an active Expense
        account you can post to — never a bank, debtor or other control account."""
        if not code:
            return
        from app.modules.finance.accounting_models import ChartOfAccounts
        acc = self.db.query(ChartOfAccounts).filter(ChartOfAccounts.account_code == code.strip()).first()
        is_header = acc is not None and self.db.query(ChartOfAccounts.id).filter(
            ChartOfAccounts.parent_account_id == acc.id).first() is not None
        if acc is None or not acc.is_active or is_header or (acc.account_type or "").lower() != "expense":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Account {code} can't take an expense: choose an active expense account (not a heading).",
            )

    def update_expense(self, expense_id: int, data: schemas.ExpenseUpdate, updated_by: Optional[int] = None) -> models.Expenses:
        expense = self._locked(expense_id)   # an approval that arrives meanwhile waits, then sees the new amount
        if expense.status not in ("pending", "rejected"):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Cannot update expense in '{expense.status}' status")
        from app.modules.finance.posting_dates import check_posting_date
        check_posting_date(self.db, getattr(data, "expense_date", None), "Expense date")
        self._check_expense_account(getattr(data, "account_code", None))
        fields = data.model_dump(exclude_none=True)
        if {"vendor_name", "receipt_number", "expense_amount"} & fields.keys():
            self._check_same_bill(fields.get("vendor_name", expense.vendor_name), fields.get("receipt_number", expense.receipt_number),
                                  fields.get("expense_amount", expense.expense_amount), exclude_id=expense_id)
        changes = diff_changes({k: getattr(expense, k) for k in fields}, fields)
        if changes:
            log_audit(self.db, user_id=updated_by or 0, action="update", entity_type="expense", entity_id=expense_id, changes=changes)
        if expense.status == ExpenseStatus.REJECTED:  # corrected: it goes for approval again by itself
            expense.status = ExpenseStatus.SUBMITTED
            expense.submitted_by = updated_by or expense.submitted_by
            expense.rejection_reason = None
            log_audit(self.db, user_id=updated_by or 0, action="submit", entity_type="expense", entity_id=expense_id,
                      changes={"status": ExpenseStatus.SUBMITTED})
        return self.attach_user_names(self.repo.update(expense_id, data))

    def get_expense(self, expense_id: int) -> models.Expenses:
        expense = self.repo.get_by_id(expense_id)
        if not expense:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Expense with id {expense_id} not found")
        return self.attach_user_names(expense)

    def list_expenses(self, filters: schemas.ExpenseListFilter) -> dict:
        items, total = self.repo.get_all(filters)
        return {"items": self.attach_user_names(list(items)), "total": total}

    def submit_expense(self, expense_id: int, submitted_by: int) -> models.Expenses:
        # Lock row to prevent concurrent status mutation
        expense = self.db.query(models.Expenses).filter(
            models.Expenses.id == expense_id
        ).with_for_update().first()
        if not expense:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Expense with id {expense_id} not found")
        if expense.status not in (ExpenseStatus.PENDING, ExpenseStatus.REJECTED):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Cannot submit expense in '{expense.status}' status")
        expense.status = ExpenseStatus.SUBMITTED
        expense.submitted_by = submitted_by
        expense.rejection_reason = None
        log_audit(self.db, user_id=submitted_by, action="submit", entity_type="expense", entity_id=expense_id, changes={"status": ExpenseStatus.SUBMITTED})
        self.db.commit()
        self.db.refresh(expense)
        return self.attach_user_names(expense)

    def approve_expense(
        self, expense_id: int, approved_by: int, remarks: str = None, maker_checker: bool = True,
    ) -> models.Expenses:
        from datetime import datetime
        # SELECT FOR UPDATE to prevent double-approval race condition
        expense = self.db.query(models.Expenses).filter(
            models.Expenses.id == expense_id
        ).with_for_update().first()
        if not expense:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Expense with id {expense_id} not found")
        if expense.status != ExpenseStatus.SUBMITTED:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Cannot approve expense in '{expense.status}' status")
        # Maker-checker, as for journal entries: whoever entered, changed or submitted the expense can't approve it.
        if maker_checker and approved_by is not None:
            if approved_by in (expense.submitted_by, expense.created_by):
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You cannot approve an expense you submitted")
            if changed_by(self.db, "expense", expense_id, approved_by):
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You cannot approve an expense you changed")
        expense.status = ExpenseStatus.APPROVED
        expense.approved_by = approved_by
        expense.approved_date = tz.now()
        if remarks:
            expense.remarks = (expense.remarks or "") + f"\n[Approval] {remarks}"
        log_audit(self.db, user_id=approved_by, action="approve", entity_type="expense", entity_id=expense_id, changes={"status": ExpenseStatus.APPROVED})
        self.db.commit()
        self.db.refresh(expense)
        return self.attach_user_names(expense)

    def reject_expense(self, expense_id: int, rejected_by: int, rejection_reason: str) -> models.Expenses:
        # SELECT FOR UPDATE to prevent double-processing race condition
        expense = self.db.query(models.Expenses).filter(
            models.Expenses.id == expense_id
        ).with_for_update().first()
        if not expense:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Expense with id {expense_id} not found")
        if expense.status != ExpenseStatus.SUBMITTED:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Cannot reject expense in '{expense.status}' status")
        expense.status = ExpenseStatus.REJECTED
        expense.approved_by = rejected_by
        expense.rejection_reason = rejection_reason
        log_audit(self.db, user_id=rejected_by, action="reject", entity_type="expense", entity_id=expense_id, changes={"status": ExpenseStatus.REJECTED, "reason": rejection_reason})
        self.db.commit()
        self.db.refresh(expense)
        return self.attach_user_names(expense)

    def process_payment(self, expense_id: int, payment_data: schemas.ExpensePayment, processed_by: int) -> models.Expenses:
        from datetime import date as date_type
        from app.modules.finance.posting_dates import check_posting_date
        check_posting_date(self.db, getattr(payment_data, "payment_date", None), "Payment date")
        # SELECT FOR UPDATE to prevent double-payment race condition
        expense = self.db.query(models.Expenses).filter(
            models.Expenses.id == expense_id
        ).with_for_update().first()
        if not expense:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Expense with id {expense_id} not found")
        if expense.status != ExpenseStatus.APPROVED:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Cannot process payment for expense in '{expense.status}' status")
        method = payment_data.payment_method.strip().lower().replace(" ", "_")
        amount = Decimal(str(expense.expense_amount or 0))
        if method == "cash":
            # Same rule as a cash bank deposit: you can't pay out cash the till doesn't hold.
            lock_till(self.db, expense.branch_code)
            available = branch_cash_available(self.db, expense.branch_code)
            if available is not None and amount - available > Decimal("0.005"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Only Rs. {max(available, Decimal('0')):,.2f} cash on hand. "
                        "Pay by bank, or deposit cash first."
                    ),
                )
        bank_label = None
        if payment_data.bank_account_id is not None and method != "cash":
            from app.modules.finance.accounting_models import BankAccount
            bank = self.db.query(BankAccount).filter(BankAccount.id == payment_data.bank_account_id).first()
            if bank is None or not bank.is_active:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                    detail="Choose an active bank account to pay from.")
            bank_label = " ".join(x for x in (bank.name, bank.account_number) if x)
            # Credit the ledger account of the bank actually used, not the main bank.
            expense._pay_from_account = bank.account.account_code if bank.account else None
        expense.payment_status = PaymentStatus.PAID
        expense.payment_method = payment_data.payment_method
        expense.payment_reference = payment_data.payment_reference
        expense.payment_date = payment_data.payment_date or tz.today()
        expense.status = ExpenseStatus.PAID
        if bank_label:
            expense.remarks = (expense.remarks or "") + f"\n[Payment] Paid from bank account {bank_label}"
        if payment_data.remarks:
            expense.remarks = (expense.remarks or "") + f"\n[Payment] {payment_data.remarks}"
        changes = {
            "status": ExpenseStatus.PAID,
            "amount": str(amount),
            "payment_method": payment_data.payment_method,
            "payment_date": str(expense.payment_date),
        }
        if bank_label:
            changes["bank_account"] = bank_label
        log_audit(self.db, user_id=processed_by or 0, action="pay", entity_type="expense",
                  entity_id=expense_id, changes=changes)

        # ── GL Auto-Posting: Scenario 32 – Expense Paid ───────────────
        # With the status, in one transaction: the till check reads the ledger.
        from app.modules.finance.purchase_expense_payroll_gl import PurchaseExpensePayrollGL
        gl_err = _in_savepoint(self.db, lambda: PurchaseExpensePayrollGL(self.db).post_expense_to_gl(expense, user_id=processed_by))
        self.db.commit()
        self.db.refresh(expense)
        self.attach_user_names(expense)
        if gl_err is not None:
            import logging
            logging.getLogger(__name__).warning(f"GL posting for expense {expense.expenses_no} failed (non-blocking): {gl_err}")
            _record_gl_commit_failure(
                self.db,
                reference_type="Expense",
                reference_id=expense.id,
                reference_no=expense.expenses_no,
                transaction_type="Expense",
                entry_date=expense.payment_date,
                branch_code=expense.branch_code,
                description=f"Expense payment GL commit failed ({expense.expenses_no})",
                error=gl_err,
                user_id=processed_by,
            )
        # ────────────────────────────────────────────────────────────────
        
        return expense

    def record_expense(
        self, expense_id: int, record_data: schemas.ExpenseRecord, user_id: Optional[int] = None
    ) -> models.Expenses:
        expense = self._locked(expense_id)
        if expense.status != ExpenseStatus.PAID:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Cannot record expense in '{expense.status}' status")
        new_account = (record_data.account_code or "").strip()
        # The payment was already posted to the GL (Dr <expense account> / Cr cash|bank).
        # Changing the account code afterwards must move the amount in the ledger too,
        # otherwise the expense says e.g. 5130 while the GL still carries it on 5190.
        from app.modules.finance.purchase_expense_payroll_gl import PurchaseExpensePayrollGL
        gl = PurchaseExpensePayrollGL(self.db)
        booked = gl.expense_posted_accounts(expense)
        if booked and set(booked) != {new_account}:
            from app.modules.finance.accounting_models import ChartOfAccounts
            acct = self.db.query(ChartOfAccounts).filter(ChartOfAccounts.account_code == new_account).first()
            if acct is None or not acct.is_active:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                    detail=f"Account {new_account!r} is not an active chart-of-accounts account")
            if acct.account_type != "Expense":
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                    detail=f"Account {new_account} is a {acct.account_type} account; an expense can only be recorded to an Expense account")
            has_children = self.db.query(ChartOfAccounts.id).filter(
                ChartOfAccounts.parent_account_id == acct.id).first() is not None
            if has_children:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                    detail=f"Account {new_account} is a header account; choose one of its sub-accounts")
            try:
                gl.post_expense_reclass_to_gl(
                    expense, new_account,
                    user_id=user_id if user_id is not None else (expense.approved_by or 0),
                )
            except ValueError as err:
                self.db.rollback()
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                    detail=f"Could not reclassify the posted expense: {err}")
        expense.account_code = new_account
        expense.cost_center = record_data.cost_center
        expense.status = "recorded"
        if record_data.remarks:
            expense.remarks = (expense.remarks or "") + f"\n[Recording] {record_data.remarks}"
        log_audit(self.db, user_id=user_id or 0, action="record", entity_type="expense", entity_id=expense_id,
                  changes={"status": "recorded", "account_code": new_account})
        self.db.commit()
        self.db.refresh(expense)
        return self.attach_user_names(expense)

    def delete_expense(self, expense_id: int, deleted_by: Optional[int] = None) -> bool:
        expense = self._locked(expense_id)
        if expense.status not in ("pending", "rejected"):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Cannot delete expense in '{expense.status}' status")
        log_audit(self.db, user_id=deleted_by or 0, action="delete", entity_type="expense", entity_id=expense_id,
                  changes={"expenses_no": expense.expenses_no, "expense_amount": str(expense.expense_amount)})
        self.db.delete(expense)
        self.db.commit()
        return True

class CustomerAdvancePaymentService:
    def __init__(self, db: Session):
        self.repo = repository.CustomerAdvancePaymentRepository(db)
        self.db = db
    
    def create_advance_payment(self, advance: schemas.CustomerAdvancePaymentCreate, user_id: int = 0) -> CustomerAdvancePayments:
        # ── Validate branch is active ──
        if hasattr(advance, 'branch_code') and advance.branch_code:
            from app.common.branch_validation import validate_branch_is_active
            validate_branch_is_active(self.db, advance.branch_code)

        # Validate customer is active
        from app.modules.customers.models import Customer
        customer = self.db.query(Customer).filter(Customer.id == advance.customer_id).first()
        if not customer:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Customer with id {advance.customer_id} not found"
            )
        if not customer.active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Customer '{customer.customer_name}' {customer.not_active_reason()} before creating an advance payment."
            )

        refuse_repeat(self.db, CustomerAdvancePayments, "advance", {
            k: getattr(advance, k) for k in ("customer_id", "payment_method", "branch_code", "payment_amount", "cheque_date", "quote_id", "remarks")})

        # Enforce one advance per quotation
        if advance.quote_id:
            from app.modules.sales.quotation_models import SalesQuote
            quote = self.db.query(SalesQuote.customer_id, SalesQuote.quote_no).filter(SalesQuote.id == advance.quote_id).first()
            if quote is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quotation not found")
            if quote.customer_id and quote.customer_id != advance.customer_id:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Quotation {quote.quote_no} belongs to another customer.")
            from app.modules.customers.models import CustomerAdvancePayments as CAP
            existing = self.db.query(CAP).filter(
                CAP.quote_id == advance.quote_id,
                CAP.active == True
            ).first()
            if existing:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"An advance payment already exists for this quotation."
                )

        db_advance = self.repo.create(advance, created_by=user_id)
        
        # ── GL Auto-Posting: Customer Advance Receipt (Gap B2) ───────────
        try:
            from app.modules.finance.purchase_expense_payroll_gl import PurchaseExpensePayrollGL
            gl_service = PurchaseExpensePayrollGL(self.db)
            gl_service.post_customer_advance_receipt_to_gl(db_advance, user_id=user_id)
            self.db.commit()
        except Exception as gl_err:
            import logging
            logging.getLogger(__name__).warning(
                f"GL posting for customer advance {db_advance.advance_payments_no} failed (non-blocking): {gl_err}"
            )
            self.db.rollback()
            _record_gl_commit_failure(
                self.db,
                reference_type="CustomerAdvance",
                reference_id=db_advance.id,
                reference_no=db_advance.advance_payments_no,
                transaction_type="Receipt",
                entry_date=getattr(db_advance, "created_date", None),
                branch_code=getattr(db_advance, "branch_code", None),
                description=f"Customer advance GL commit failed ({db_advance.advance_payments_no})",
                error=gl_err,
                user_id=user_id,
            )
        # ─────────────────────────────────────────────────────────────────

        return db_advance
    
    def get_advance_payment(self, advance_id: int) -> CustomerAdvancePayments:
        advance = self.repo.get_by_id(advance_id)
        if not advance:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Advance payment with id {advance_id} not found"
            )
        return advance
    
    def get_customer_advances(self, customer_id: int, branch_codes: Optional[List[str]] = None) -> List[CustomerAdvancePayments]:
        rows = self.repo.get_by_customer(customer_id)
        return rows if branch_codes is None else [a for a in rows if a.branch_code in branch_codes]
    
    def list_all_advances(
        self, 
        branch_code: Optional[str] = None, 
        branch_codes: Optional[List[str]] = None,
        customer_id: Optional[int] = None
    ) -> List[CustomerAdvancePayments]:
        """List all advance payments with optional filters"""
        query = self.db.query(CustomerAdvancePayments)
        if branch_code:
            query = query.filter(CustomerAdvancePayments.branch_code == branch_code)
        elif branch_codes:
            query = query.filter(CustomerAdvancePayments.branch_code.in_(branch_codes))
        if customer_id:
            query = query.filter(CustomerAdvancePayments.customer_id == customer_id)
        return query.order_by(CustomerAdvancePayments.created_date.desc()).all()

class CustomerCreditNoteService:
    def __init__(self, db: Session):
        self.repo = repository.CustomerCreditNoteRepository(db)
        self.db = db
    
    def _check_credit_note(self, note: schemas.CustomerCreditNoteCreate) -> None:
        """A credit note is money owed to the customer: it must belong to a real customer and, when it names
        an invoice, to that customer's live invoice, never giving back more than the invoice was worth."""
        from sqlalchemy import func
        from app.modules.customers.models import Customer

        if self.db.query(Customer.id).filter(Customer.id == note.customer_id).first() is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Customer with id {note.customer_id} not found")
        if not note.invoice_no:
            return
        invoice = self.db.query(Invoice).filter(Invoice.invoice_no == note.invoice_no).with_for_update().first()
        if invoice is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Invoice {note.invoice_no} not found")
        if invoice.customer_id != note.customer_id:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invoice {note.invoice_no} belongs to another customer.")
        if invoice.status is False or invoice.approval_status in ("cancelled", "rejected"):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invoice {note.invoice_no} is cancelled.")
        given = self.db.query(func.coalesce(func.sum(CustomerCreditNotes.amount), 0)).filter(
            CustomerCreditNotes.invoice_no == note.invoice_no).scalar()
        left = Decimal(str(invoice.grand_total or 0)) - Decimal(str(given or 0))
        if note.amount > left:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail=f"Only Rs. {max(left, Decimal('0')):,.2f} of invoice {note.invoice_no} can still be credited.")

    def create_credit_note(self, credit_note: schemas.CustomerCreditNoteCreate, user_id: int = 0) -> CustomerCreditNotes:
        refuse_repeat(self.db, CustomerCreditNotes, "credit note", {
            k: getattr(credit_note, k) for k in ("customer_id", "amount", "remark", "invoice_no")})
        self._check_credit_note(credit_note)
        db_note = self.repo.create(credit_note, created_by=user_id)

        # ── GL Auto-Posting: Customer Credit Note Issued ──
        # Dr 4030 Sales Returns          (reduces revenue)
        # Cr 2530 Customer Credit Notes  (liability — owed back to customer)
        try:
            from app.modules.finance.purchase_expense_payroll_gl import PurchaseExpensePayrollGL
            if PurchaseExpensePayrollGL(self.db).post_customer_credit_note_to_gl(db_note, user_id=user_id):
                self.db.commit()
        except Exception as gl_err:
            import logging
            logging.getLogger(__name__).warning(
                f"GL posting for credit note {db_note.id} failed (non-blocking): {gl_err}"
            )
            self.db.rollback()
            _record_gl_commit_failure(
                self.db,
                reference_type="CustomerCreditNote",
                reference_id=db_note.id,
                reference_no=f"CN-{db_note.id}",
                transaction_type="Sales",
                branch_code=getattr(db_note, "branch_code", None),
                description=f"Customer credit note GL commit failed (CN #{db_note.id})",
                error=gl_err,
                user_id=user_id,
            )

        return db_note
    
    def get_credit_note(self, credit_note_id: int) -> CustomerCreditNotes:
        credit_note = self.repo.get_by_id(credit_note_id)
        if not credit_note:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Credit note with id {credit_note_id} not found"
            )
        return credit_note
    
    def branch_of(self, note: CustomerCreditNotes) -> Optional[str]:
        """The branch of the note's invoice; None for a note without one (company-wide)."""
        if not note.invoice_no:
            return None
        return self.db.query(Invoice.branch_code).filter(Invoice.invoice_no == note.invoice_no).scalar()

    def get_customer_credit_notes(self, customer_id: int, branch_codes: Optional[List[str]] = None) -> List[CustomerCreditNotes]:
        return self.list_all_credit_notes(customer_id=customer_id, branch_codes=branch_codes)
    
    def list_all_credit_notes(self, customer_id: Optional[int] = None, branch_codes: Optional[List[str]] = None) -> List[CustomerCreditNotes]:
        """List all credit notes with optional customer filter. ``branch_codes`` (a branch-limited user) hides
        the notes of other branches' invoices."""
        query = self.db.query(CustomerCreditNotes)
        if branch_codes is not None:
            query = query.filter(~self.db.query(Invoice.id).filter(
                Invoice.invoice_no == CustomerCreditNotes.invoice_no, Invoice.branch_code.notin_(branch_codes)).exists())
        if customer_id:
            query = query.filter(CustomerCreditNotes.customer_id == customer_id)
        return query.order_by(CustomerCreditNotes.date.desc()).all()
    
    def get_customer_credit_balance(self, customer_id: int, lock: bool = False) -> Decimal:
        """
        Calculate customer's available credit note balance.
        Total credit issued minus credit already redeemed (money kept as Decimal, F1).

        ``lock=True`` first takes SELECT ... FOR UPDATE on the customer's credit note rows (a fixed
        order, so no deadlocks) and only then reads the balance. A concurrent redemption therefore waits
        until the first one commits (its invoice, carrying credit_note_amount, is part of that commit) and
        then re-reads the reduced balance: the check-and-redeem is atomic and the redeemed total can never
        exceed what was issued. Callers redeeming must pass lock=True and keep the transaction open until the
        invoice is stored.
        """
        from sqlalchemy import func
        from app.modules.sales.models import Invoice

        db = self.repo.db

        if lock:
            db.query(CustomerCreditNotes.id).filter(
                CustomerCreditNotes.customer_id == customer_id
            ).order_by(CustomerCreditNotes.id).with_for_update().all()

        # Sum of all credit notes issued to customer
        total_credit_issued = db.query(
            func.coalesce(func.sum(CustomerCreditNotes.amount), 0)
        ).filter(
            CustomerCreditNotes.customer_id == customer_id
        ).scalar() or 0

        # Sum of credit notes already redeemed on active (non-voided) invoices
        total_credit_redeemed = db.query(
            func.coalesce(func.sum(Invoice.credit_note_amount), 0)
        ).filter(
            Invoice.customer_id == customer_id,
            Invoice.status == True
        ).scalar() or 0

        available_balance = Decimal(str(total_credit_issued)) - Decimal(str(total_credit_redeemed))
        return available_balance if available_balance > 0 else Decimal("0")


class CashbookService:
    """
    Cashbook service that reads from the materialized cashbook_entries table.
    
    All cash movements are automatically written to cashbook_entries via 
    database triggers when source transactions are created. Advisory locks
    per branch ensure correct running balance with concurrent writes.
    
    Money IN (triggers on INSERT):
    - Invoice receipts (cash, visa, mastercard, amex, bank transfer, cheque)
    - Customer credit settlements (late payments)
    - Customer advance payments
    - Gift voucher sales
    
    Money OUT (triggers on INSERT):
    - Supplier credit settlement payments
    - Supplier direct payments (completed/verified)
    - Supplier advance payments
    - Expenses
    - Bank deposits (transfers out)
    """
    
    def __init__(self, db: Session):
        self.db = db
    
    def get_cashbook_report(
        self,
        filters: schemas.CashbookFilter
    ) -> schemas.CashbookReport:
        """
        Generate complete cashbook report from materialized table.
        Single indexed query - 0.15s for 100k rows (vs 45s with old approach).
        """
        query = self.db.query(models.CashbookEntryRecord)
        
        # Apply filters
        if filters.branch_code:
            query = query.filter(models.CashbookEntryRecord.branch_code == filters.branch_code)
        elif filters.branch_codes:
            query = query.filter(models.CashbookEntryRecord.branch_code.in_(filters.branch_codes))
        if filters.date_from:
            query = query.filter(models.CashbookEntryRecord.transaction_date >= datetime.combine(filters.date_from, datetime.min.time()))
        if filters.date_to:
            query = query.filter(models.CashbookEntryRecord.transaction_date <= datetime.combine(filters.date_to, datetime.max.time()))
        if filters.entry_type:
            query = query.filter(models.CashbookEntryRecord.entry_type == filters.entry_type)
        if filters.payment_method:
            query = query.filter(models.CashbookEntryRecord.payment_method.ilike(f"%{filters.payment_method}%"))

        # No status filtering: the cashbook is GL-driven, so a row exists only
        # once its document posted money (e.g. a supplier payment on verification).
        from app.modules.purchasing import models as purchasing_models

        # Order newest first for display
        query = query.order_by(
            models.CashbookEntryRecord.transaction_date.desc(),
            models.CashbookEntryRecord.id.desc()
        )
        
        records = query.all()

        # Backfill readable supplier names for legacy/fallback cashbook rows.
        # Covers both direct supplier_payments and supplier_advance_payment entries.
        supplier_name_by_payment_id = {}
        supplier_payment_ids_needing_name = [
            r.source_id
            for r in records
            if r.source_table == "supplier_payments"
            and (
                not (r.party_name or "").strip()
                or (r.party_name or "").strip().lower().startswith("supplier #")
            )
        ]
        if supplier_payment_ids_needing_name:
            supplier_rows = (
                self.db.query(
                    purchasing_models.SupplierPayment.id,
                    purchasing_models.Supplier.company_name,
                )
                .join(
                    purchasing_models.Supplier,
                    purchasing_models.Supplier.id == purchasing_models.SupplierPayment.supplier_id,
                )
                .filter(purchasing_models.SupplierPayment.id.in_(supplier_payment_ids_needing_name))
                .all()
            )
            supplier_name_by_payment_id = {
                row.id: (row.company_name or "").strip()
                for row in supplier_rows
            }

        # Backfill names for supplier advance payment cashbook entries.
        advance_name_by_advance_id = {}
        advance_ids_needing_name = [
            r.source_id
            for r in records
            if r.source_table == "supplier_advance_payment"
            and (
                not (r.party_name or "").strip()
                or (r.party_name or "").strip().lower().startswith("supplier #")
            )
        ]
        if advance_ids_needing_name:
            advance_rows = (
                self.db.query(
                    purchasing_models.SupplierAdvancePayment.id,
                    purchasing_models.Supplier.company_name,
                )
                .join(
                    purchasing_models.Supplier,
                    purchasing_models.Supplier.id == purchasing_models.SupplierAdvancePayment.supplier_id,
                )
                .filter(purchasing_models.SupplierAdvancePayment.id.in_(advance_ids_needing_name))
                .all()
            )
            advance_name_by_advance_id = {
                row.id: (row.company_name or "").strip()
                for row in advance_rows
            }

        def _resolve_party_name(r) -> str:
            name_needed = not (r.party_name or "").strip() or (r.party_name or "").strip().lower().startswith("supplier #")
            if r.source_table == "supplier_payments" and name_needed:
                return supplier_name_by_payment_id.get(r.source_id) or r.party_name
            if r.source_table == "supplier_advance_payment" and name_needed:
                return advance_name_by_advance_id.get(r.source_id) or r.party_name
            return r.party_name
        
        def _normalize_payment_method(raw: str) -> str:
            if not raw:
                return ""
            mapping = {
                "cash": "Cash",
                "card": "Card",
                "visa": "Visa",
                "mastercard": "Mastercard",
                "amex": "Amex",
                "card_amex": "Amex",
                "cheque": "Cheque",
                "bank_transfer": "Bank Transfer",
                "bank transfer": "Bank Transfer",
                "banktransfer": "Bank Transfer",
                "credit": "Credit",
                "credit_card": "Credit Card",
                "credit card": "Credit Card",
                "online_payment": "Online Payment",
                "online payment": "Online Payment",
                "mobile_payment": "Mobile Payment",
                "mobile payment": "Mobile Payment",
            }
            return mapping.get(raw.strip().lower(), raw.strip().title())

        # Convert DB records to schema entries
        entries = [
            schemas.CashbookEntry(
                id=r.id,
                entry_type=r.entry_type,
                transaction_date=r.transaction_date,
                reference_no=r.reference_no,
                description=r.description or "",
                party_name=_resolve_party_name(r),
                payment_method=_normalize_payment_method(r.payment_method),
                money_in=Decimal(str(r.money_in)) if r.money_in else Decimal("0"),
                money_out=Decimal(str(r.money_out)) if r.money_out else Decimal("0"),
                running_balance=Decimal(str(r.running_balance)) if r.running_balance else Decimal("0"),
                branch_code=r.branch_code,
                source_table=r.source_table,
                source_id=r.source_id
            )
            for r in records
        ]
        
        # Always recalculate running_balance in Python.
        # The stored value in the materialized table can be stale when entries
        # are inserted out of chronological order (e.g. an advance payment with
        # a payment_date of 4/27 00:00 is inserted AFTER an invoice receipt at
        # 4/27 19:39 — the trigger uses ORDER BY transaction_date DESC so it
        # picks the invoice as "last" and skips the advance, leaving all
        # subsequent stored balances wrong).
        sorted_entries = list(reversed(entries))  # oldest first
        running_balance = Decimal("0")
        opening_balance_seed = Decimal("0")
        till_opening = Decimal("0")

        # Seed with the running balance of the last entry BEFORE the date range
        # (so the table shows balances relative to the true opening balance).
        # One branch, the user's branches, or (no filter) every branch.
        if filters.branch_code:
            branch_cond = models.CashbookEntryRecord.branch_code == filters.branch_code
        elif filters.branch_codes:  # same rule as the entry list above
            branch_cond = models.CashbookEntryRecord.branch_code.in_(filters.branch_codes)
        else:
            branch_cond = true()
        if filters.date_from:
            opening_entry = self.db.query(models.CashbookEntryRecord.id).filter(
                branch_cond,
                models.CashbookEntryRecord.transaction_date < datetime.combine(filters.date_from, datetime.min.time())
            ).first()
            if opening_entry:
                # The opening entry's stored running_balance may itself be stale,
                # so recompute it from scratch for the whole history before the
                # date range and use the final value as the seed.
                pre_records = self.db.query(models.CashbookEntryRecord).filter(
                    branch_cond,
                    models.CashbookEntryRecord.transaction_date < datetime.combine(filters.date_from, datetime.min.time())
                ).order_by(
                    models.CashbookEntryRecord.transaction_date.asc(),
                    models.CashbookEntryRecord.id.asc()
                ).all()
                pre_balance = Decimal("0")
                for pr in pre_records:
                    pre_balance += self._balance_effect(pr)
                    till_opening += self._till_effect(pr)
                running_balance = pre_balance
                opening_balance_seed = pre_balance

        for entry in sorted_entries:
            running_balance = running_balance + self._balance_effect(entry)
            entry.running_balance = running_balance

        entries = list(reversed(sorted_entries))  # back to newest first

        # Calculate summary
        summary = self._calculate_summary(entries, opening_balance=opening_balance_seed)
        till_closing = till_opening + sum((self._till_effect(e) for e in entries), Decimal("0"))
        summary.cash_opening_balance = till_opening
        summary.cash_closing_balance = till_closing
        summary.bank_opening_balance = summary.opening_balance - till_opening
        summary.bank_closing_balance = summary.closing_balance - till_closing

        return schemas.CashbookReport(
            entries=entries,
            summary=summary,
            date_from=filters.date_from,
            date_to=filters.date_to,
            branch_code=filters.branch_code,
            entry_count=len(entries)
        )
    
    @staticmethod
    def _balance_effect(entry) -> Decimal:
        """Effect of one cashbook row on the cash + bank balance (a deposit is a transfer)."""
        if entry.entry_type == "bank_deposit":
            return Decimal("0")
        mi = Decimal(str(entry.money_in)) if entry.money_in else Decimal("0")
        mo = Decimal(str(entry.money_out)) if entry.money_out else Decimal("0")
        return mi - mo

    @staticmethod
    def _till_effect(entry) -> Decimal:
        """Effect of one cashbook row on cash in hand (cash + cheques not yet banked).

        A bank deposit takes the money out of the till (into the bank); card and
        bank-transfer rows never touch the till."""
        mi = Decimal(str(entry.money_in)) if entry.money_in else Decimal("0")
        mo = Decimal(str(entry.money_out)) if entry.money_out else Decimal("0")
        if entry.entry_type == "bank_deposit":
            return -mo
        if (entry.payment_method or "").strip().lower() in ("cash", "cheque"):
            return mi - mo
        return Decimal("0")

    def _calculate_summary(self, entries: List[schemas.CashbookEntry], opening_balance: Decimal = Decimal("0")) -> schemas.CashbookSummary:
        """Calculate summary statistics from entries"""
        summary = schemas.CashbookSummary()
        summary.opening_balance = opening_balance
        
        for entry in entries:
            summary.total_money_in += entry.money_in
            summary.total_money_out += entry.money_out
            
            # Breakdown by type - amounts and counts
            if entry.entry_type == "invoice_receipt":
                summary.invoice_receipts += entry.money_in
                summary.invoice_receipts_count += 1
            elif entry.entry_type == "customer_credit_settle":
                summary.customer_credit_settlements += entry.money_in
                summary.customer_credit_settlements_count += 1
            elif entry.entry_type == "customer_advance":
                summary.customer_advances += entry.money_in
                summary.customer_advances_count += 1
            elif entry.source_table == "supplier_advance_payment":
                # Supplier advance trigger uses entry_type='supplier_payment'
                # but source_table correctly identifies advances
                summary.supplier_advances_out += entry.money_out
                summary.supplier_advances_out_count += 1
            elif entry.entry_type == "supplier_payment" or entry.source_table == "supplier_payments":
                summary.supplier_payments += entry.money_out
                summary.supplier_payments_count += 1
            elif entry.entry_type == "purchase_return":
                summary.purchase_returns_in += entry.money_in
                summary.purchase_returns_in_count += 1
            elif entry.entry_type == "expense":
                summary.expenses += entry.money_out
                summary.expenses_count += 1
            elif entry.entry_type == "bank_deposit":
                summary.bank_deposits += entry.money_out
                summary.bank_deposits_count += 1
            elif entry.entry_type == "voucher_sale":
                summary.voucher_sales += entry.money_in
                summary.voucher_sales_count += 1
        
        # A bank deposit moves money from the till to the bank: both are in the
        # cashbook, so it leaves the cash + bank balance unchanged (as day-end).
        summary.net_movement = summary.total_money_in - summary.total_money_out + summary.bank_deposits
        summary.closing_balance = summary.opening_balance + summary.net_movement
        
        return summary


# =============================================================================
# PETTY CASH SERVICE (Scenario 25)
# =============================================================================

class PettyCashService:
    def __init__(self, db: Session):
        self.db = db

    # ── Helpers ───────────────────────────────────────────────────────────

    def _generate_fund_no(self) -> str:
        """Generate unique petty cash fund number: PCF-YYYYMM-NNNN.
        Uses advisory lock to prevent duplicate numbers under concurrency.
        """
        from sqlalchemy import text
        prefix = f"PCF-{tz.today().strftime('%Y%m')}-"
        self.db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:prefix))"), {"prefix": prefix})
        last = self.db.query(models.PettyCash).filter(
            models.PettyCash.petty_cash_no.like(f"{prefix}%")
        ).order_by(models.PettyCash.petty_cash_no.desc()).first()

        if last and last.petty_cash_no.startswith(prefix):
            try:
                seq = int(last.petty_cash_no.split("-")[-1]) + 1
            except (ValueError, IndexError):
                seq = 1
        else:
            seq = 1
        return f"{prefix}{seq:04d}"

    def _generate_txn_no(self, txn_type: str) -> str:
        """Generate unique transaction number: PCT-EXP-YYYYMM-NNNN or PCT-REP-YYYYMM-NNNN.
        Uses advisory lock to prevent duplicate numbers under concurrency.
        """
        from sqlalchemy import text
        tag = "EXP" if txn_type == "expense" else "REP"
        prefix = f"PCT-{tag}-{tz.today().strftime('%Y%m')}-"
        self.db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:prefix))"), {"prefix": prefix})
        last = self.db.query(models.PettyCashTransaction).filter(
            models.PettyCashTransaction.transaction_no.like(f"{prefix}%")
        ).order_by(models.PettyCashTransaction.transaction_no.desc()).first()

        if last and last.transaction_no.startswith(prefix):
            try:
                seq = int(last.transaction_no.split("-")[-1]) + 1
            except (ValueError, IndexError):
                seq = 1
        else:
            seq = 1
        return f"{prefix}{seq:04d}"

    def _get_fund(self, fund_id: int) -> models.PettyCash:
        fund = self.db.query(models.PettyCash).filter(
            models.PettyCash.id == fund_id
        ).first()
        if not fund:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Petty cash fund with id {fund_id} not found"
            )
        return fund

    def _get_active_fund(self, fund_id: int, lock: bool = False) -> models.PettyCash:
        """Get active fund. If lock=True, acquires SELECT FOR UPDATE to prevent
        concurrent balance mutations (same pattern as cashbook advisory locks)."""
        if lock:
            fund = self.db.query(models.PettyCash).filter(
                models.PettyCash.id == fund_id
            ).with_for_update().first()
            if not fund:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Petty cash fund with id {fund_id} not found"
                )
        else:
            fund = self._get_fund(fund_id)
        if fund.status != "active":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Petty cash fund {fund.petty_cash_no} is {fund.status}. Only active funds can accept transactions."
            )
        return fund

    # ── 1. OPEN Petty Cash Fund ──────────────────────────────────────────

    def open_fund(self, data: schemas.PettyCashFundCreate, user_id: int = None) -> models.PettyCash:
        """
        Open a new petty cash fund at a branch.
        Sets opening_balance = current_balance, status = 'active'.
        GL: Dr 1030 Petty Cash / Cr 1020 Bank Account (or 1010 Cash)
        """
        amount = Decimal(str(data.opening_balance))
        if amount <= 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Opening balance must be greater than zero"
            )
        from app.common.branch_validation import validate_branch_is_active
        validate_branch_is_active(self.db, data.branch_code)

        fund = models.PettyCash(
            petty_cash_no=self._generate_fund_no(),
            opening_balance=amount,
            current_balance=amount,
            branch_code=data.branch_code,
            opened_by=data.opened_by,
            opened_date=tz.today(),
            status="active",
            remarks=data.remarks,
            created_date=tz.now(),
        )
        self.db.add(fund)
        self.db.flush()

        # GL: Dr 1030 Petty Cash / Cr 1020 Bank Account
        self._post_gl(
            fund=fund,
            debit_account=posting_ref("PETTY_CASH"),
            credit_account=posting_ref("BANK"),
            amount=amount,
            description=f"Petty cash fund opened - {fund.petty_cash_no}",
            je_prefix="JE-PCF",
            transaction_type="PettyCash",
            reference_type="PettyCashFund",
            reference_id=fund.id,
            reference_no=fund.petty_cash_no,
            user_id=user_id or data.opened_by or 0,
        )

        self.db.commit()
        self.db.refresh(fund)
        return fund

    # ── 2. RECORD Petty Cash Expense ─────────────────────────────────────

    def record_expense(self, data: schemas.PettyCashExpenseCreate, user_id: int = None) -> models.PettyCashTransaction:
        """
        Record petty cash expense. Deducts from fund's current_balance.
        GL: Dr 5xxx Expense / Cr 1030 Petty Cash
        Uses SELECT FOR UPDATE on fund row to prevent concurrent balance corruption.
        """
        from app.modules.finance.posting_dates import check_posting_date
        check_posting_date(self.db, data.transaction_date, "Expense date")
        fund = self._get_active_fund(data.petty_cash_id, lock=True)
        amount = Decimal(str(data.amount))
        refuse_repeat(self.db, models.PettyCashTransaction, "petty cash expense", {
            "petty_cash_id": fund.id, "transaction_type": "expense", "amount": amount, "expense_type": data.expense_type,
            "recipient_name": data.recipient_name, "purpose": data.purpose, "receipt_number": data.receipt_number,
            "remarks": data.remarks, "transaction_date": data.transaction_date or tz.today()})

        if amount <= 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Expense amount must be greater than zero"
            )

        current = Decimal(str(fund.current_balance))
        if amount > current:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Insufficient petty cash balance. Available: {current}, Requested: {amount}"
            )

        new_balance = current - amount
        fund.current_balance = new_balance

        txn = models.PettyCashTransaction(
            transaction_no=self._generate_txn_no("expense"),
            petty_cash_id=fund.id,
            transaction_type="expense",
            amount=amount,
            balance_after=new_balance,
            expense_type=data.expense_type,
            recipient_name=data.recipient_name,
            purpose=data.purpose,
            receipt_number=data.receipt_number,
            # What the user typed (purpose / recipient), not the category code.
            description=data.description
            or " – ".join(p for p in ((data.purpose or "").strip(), (data.recipient_name or "").strip()) if p)
            or f"{(data.expense_type or 'petty cash').replace('_', ' ').capitalize()} expense",
            transaction_date=data.transaction_date or tz.today(),
            recorded_by=data.recorded_by,
            branch_code=fund.branch_code,
            remarks=data.remarks,
            created_date=tz.now(),
        )
        self.db.add(txn)
        self.db.flush()

        # GL: Dr expense account / Cr 1030 Petty Cash
        from app.modules.finance.posting_rules import expense_ref
        expense_account = expense_ref(data.expense_type)

        self._post_gl(
            fund=fund,
            debit_account=expense_account,
            credit_account=posting_ref("PETTY_CASH"),
            amount=amount,
            description=f"Petty cash expense - {data.expense_type} | {fund.petty_cash_no} | TxnID: {txn.id}",
            je_prefix="JE-PCE",
            transaction_type="PettyCashExpense",
            reference_type="PettyCashTransaction",
            reference_id=txn.id,
            reference_no=txn.transaction_no,
            user_id=user_id or data.recorded_by or 0,
            entry_date=txn.transaction_date,
        )

        self.db.commit()
        self.db.refresh(txn)
        return txn

    # ── 3. REPLENISH Petty Cash Fund ─────────────────────────────────────

    def replenish_fund(self, data: schemas.PettyCashReplenishCreate, user_id: int = None) -> models.PettyCashTransaction:
        """
        Replenish petty cash fund. Adds to fund's current_balance.
        GL: Dr 1030 Petty Cash / Cr 1020 Bank Account
        Uses SELECT FOR UPDATE on fund row to prevent concurrent balance corruption.
        """
        from app.modules.finance.posting_dates import check_posting_date
        check_posting_date(self.db, data.transaction_date, "Top-up date")
        fund = self._get_active_fund(data.petty_cash_id, lock=True)
        amount = Decimal(str(data.amount))
        refuse_repeat(self.db, models.PettyCashTransaction, "top-up", {
            "petty_cash_id": fund.id, "transaction_type": "replenishment", "amount": amount, "remarks": data.remarks,
            "description": data.description or "Fund replenishment", "transaction_date": data.transaction_date or tz.today()})

        if amount <= 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Replenishment amount must be greater than zero"
            )

        current = Decimal(str(fund.current_balance))
        new_balance = current + amount
        fund.current_balance = new_balance

        txn = models.PettyCashTransaction(
            transaction_no=self._generate_txn_no("replenishment"),
            petty_cash_id=fund.id,
            transaction_type="replenishment",
            amount=amount,
            balance_after=new_balance,
            approved_by=data.approved_by,
            description=data.description or "Fund replenishment",
            transaction_date=data.transaction_date or tz.today(),
            recorded_by=data.recorded_by,
            branch_code=fund.branch_code,
            remarks=data.remarks,
            created_date=tz.now(),
        )
        self.db.add(txn)
        self.db.flush()

        # GL: Dr 1030 Petty Cash / Cr 1020 Bank Account
        self._post_gl(
            fund=fund,
            debit_account=posting_ref("PETTY_CASH"),
            credit_account=posting_ref("BANK"),
            amount=amount,
            description=f"Petty cash replenishment | {fund.petty_cash_no} | TxnID: {txn.id}",
            je_prefix="JE-PCR",
            transaction_type="PettyCashReplenishment",
            reference_type="PettyCashTransaction",
            reference_id=txn.id,
            reference_no=txn.transaction_no,
            user_id=user_id or data.recorded_by or 0,
            entry_date=txn.transaction_date,
        )

        self.db.commit()
        self.db.refresh(txn)
        return txn

    # ── 4. CLOSE / RECONCILE Petty Cash Fund ─────────────────────────────

    def reconcile_and_close(
        self, fund_id: int, data: schemas.PettyCashReconcileRequest, user_id: int = None
    ) -> schemas.PettyCashReconcileResponse:
        """
        Close and reconcile a petty cash fund.
        Compares physical cash count with expected (current_balance).
        Records discrepancy in remarks if any.
        GL for remaining balance: Dr 1020 Bank / Cr 1030 Petty Cash (return to bank)
        """
        fund = self._get_active_fund(fund_id, lock=True)

        expected = Decimal(str(fund.current_balance))
        physical = Decimal(str(data.physical_cash_count))
        discrepancy = physical - expected

        # Record discrepancy in remarks
        discrepancy_note = ""
        if discrepancy != 0:
            direction = "surplus" if discrepancy > 0 else "shortage"
            discrepancy_note = f" | Cash {direction} of {abs(discrepancy)}"

        fund.status = "closed"
        fund.closing_balance = physical  # Actual physical cash
        fund.closed_by = data.closed_by
        fund.closed_date = tz.today()
        fund.remarks = (fund.remarks or "") + (
            f" | Closed: expected={expected}, actual={physical}{discrepancy_note}"
            + (f" | {data.remarks}" if data.remarks else "")
        )

        # GL: Return remaining petty cash to bank
        # Dr 1020 Bank Account / Cr 1030 Petty Cash (for the physical amount returned)
        if physical > 0:
            self._post_gl(
                fund=fund,
                debit_account=posting_ref("BANK"),
                credit_account=posting_ref("PETTY_CASH"),
                amount=physical,
                description=f"Petty cash fund closed - balance returned to bank | {fund.petty_cash_no}",
                je_prefix="JE-PCC",
                transaction_type="PettyCashClosure",
                reference_type="PettyCashFund",
                reference_id=fund.id,
                reference_no=fund.petty_cash_no,
                user_id=user_id or data.closed_by or 0,
            )

        # If there's a shortage, post the discrepancy to miscellaneous expense
        if discrepancy < 0:
            self._post_gl(
                fund=fund,
                debit_account=posting_ref("EXPENSE"),  # 5190 Miscellaneous expense (cash shortage)
                credit_account=posting_ref("PETTY_CASH"),
                amount=abs(discrepancy),
                description=f"Petty cash shortage on closure | {fund.petty_cash_no}",
                je_prefix="JE-PCD",
                transaction_type="PettyCashDiscrepancy",
                reference_type="PettyCashFund",
                reference_id=fund.id,
                reference_no=fund.petty_cash_no,
                user_id=user_id or data.closed_by or 0,
            )
        elif discrepancy > 0:
            # Surplus — credit goes to other income
            self._post_gl(
                fund=fund,
                debit_account=posting_ref("PETTY_CASH"),
                credit_account=posting_ref("OTHER_INCOME"),  # 4190 Miscellaneous Income
                amount=discrepancy,
                description=f"Petty cash surplus on closure | {fund.petty_cash_no}",
                je_prefix="JE-PCD",
                transaction_type="PettyCashDiscrepancy",
                reference_type="PettyCashFund",
                reference_id=fund.id,
                reference_no=fund.petty_cash_no,
                user_id=user_id or data.closed_by or 0,
            )

        self.db.commit()
        self.db.refresh(fund)

        has_disc = discrepancy != 0
        msg = "Fund closed successfully."
        if has_disc:
            direction = "surplus" if discrepancy > 0 else "shortage"
            msg += f" Cash {direction} of Rs. {abs(discrepancy):,.2f} recorded."

        return schemas.PettyCashReconcileResponse(
            fund=schemas.PettyCashFundResponse.model_validate(fund),
            expected_balance=expected,
            physical_cash_count=physical,
            discrepancy=discrepancy,
            has_discrepancy=has_disc,
            message=msg,
        )

    # ── Read / List operations ───────────────────────────────────────────

    def get_fund(self, fund_id: int) -> models.PettyCash:
        return self._get_fund(fund_id)

    def get_fund_with_transactions(self, fund_id: int) -> models.PettyCash:
        from sqlalchemy.orm import joinedload
        fund = self.db.query(models.PettyCash).options(
            joinedload(models.PettyCash.transactions)
        ).filter(models.PettyCash.id == fund_id).first()
        if not fund:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Petty cash fund with id {fund_id} not found"
            )
        return fund

    def list_funds(self, filters: schemas.PettyCashListFilter) -> list:
        query = self.db.query(models.PettyCash).filter(
            models.PettyCash.petty_cash_no.isnot(None)  # Only fund records
        )
        if filters.branch_code:
            query = query.filter(models.PettyCash.branch_code == filters.branch_code)
        elif filters.branch_codes:
            query = query.filter(models.PettyCash.branch_code.in_(filters.branch_codes))
        if filters.status:
            query = query.filter(models.PettyCash.status == filters.status)
        if filters.date_from:
            query = query.filter(models.PettyCash.opened_date >= filters.date_from)
        if filters.date_to:
            query = query.filter(models.PettyCash.opened_date <= filters.date_to)
        return query.order_by(models.PettyCash.created_date.desc()).offset(
            filters.skip
        ).limit(filters.limit).all()

    def list_transactions(self, fund_id: int, skip: int = 0, limit: int = 100) -> list:
        self._get_fund(fund_id)  # Validate fund exists
        return self.db.query(models.PettyCashTransaction).filter(
            models.PettyCashTransaction.petty_cash_id == fund_id
        ).order_by(
            models.PettyCashTransaction.transaction_date.desc()
        ).offset(skip).limit(limit).all()

    def get_fund_summary(self, fund_id: int) -> schemas.PettyCashSummary:
        fund = self._get_fund(fund_id)
        txns = self.db.query(models.PettyCashTransaction).filter(
            models.PettyCashTransaction.petty_cash_id == fund_id
        ).all()

        expenses = [t for t in txns if t.transaction_type == "expense"]
        replenishments = [t for t in txns if t.transaction_type == "replenishment"]
        total_exp = sum(Decimal(str(t.amount)) for t in expenses)
        total_rep = sum(Decimal(str(t.amount)) for t in replenishments)
        last_date = max((t.transaction_date for t in txns), default=None) if txns else None

        return schemas.PettyCashSummary(
            fund_id=fund.id,
            petty_cash_no=fund.petty_cash_no,
            branch_code=fund.branch_code,
            status=fund.status,
            opening_balance=Decimal(str(fund.opening_balance)),
            current_balance=Decimal(str(fund.current_balance)),
            total_expenses=total_exp,
            total_replenishments=total_rep,
            expense_count=len(expenses),
            replenishment_count=len(replenishments),
            last_transaction_date=last_date,
        )

    # ── GL Helper ────────────────────────────────────────────────────────

    def _post_gl(
        self,
        fund: models.PettyCash,
        debit_account: str,
        credit_account: str,
        amount: Decimal,
        description: str,
        je_prefix: str,
        transaction_type: str,
        reference_type: str,
        reference_id: int,
        reference_no: str,
        user_id: int,
        entry_date: date = None,
    ):
        """Post a petty cash GL entry using PurchaseExpensePayrollGL helper."""
        try:
            from app.modules.finance.purchase_expense_payroll_gl import PurchaseExpensePayrollGL
            gl = PurchaseExpensePayrollGL(self.db)

            lines = [
                {
                    "account_code": debit_account,
                    "debit": amount,
                    "credit": Decimal("0"),
                    "description": description,
                },
                {
                    "account_code": credit_account,
                    "debit": Decimal("0"),
                    "credit": amount,
                    "description": description,
                },
            ]

            je = gl._create_je_and_post(
                entry_date=entry_date or tz.today(),
                description=f"Auto GL - {transaction_type} | {description}",
                lines=lines,
                branch_code=fund.branch_code,
                user_id=user_id,
                je_prefix=je_prefix,
                transaction_type=transaction_type,
                reference_type=reference_type,
                reference_id=reference_id,
                reference_no=reference_no,
                # Opening, closing and the closing difference all reference the fund:
                # tell them apart, or closing is deduplicated against the opening.
                marker=f"{transaction_type} {reference_type} ID: {reference_id}",
            )
            if je:
                import logging
                logging.getLogger(__name__).info(
                    f"✅ GL Posted: {transaction_type} → JE {je.journal_entry_no} "
                    f"(Dr {debit_account} / Cr {credit_account}) Amount: {amount}"
                )
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning(f"Petty cash GL posting failed: {e}")


class CreditPaymentService:
    def __init__(self, db: Session):
        self.repo = repository.CreditPaymentRepository(db)

    def get_payment(self, payment_id: int):
        payment = self.repo.get_by_id(payment_id)
        if not payment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Credit payment with id {payment_id} not found"
            )
        return payment

    def list_payments(self, filters: schemas.PaymentListFilter) -> List[models.CreditPayments]:
        return self.repo.get_all(filters)


class CashPaymentService:
    def __init__(self, db: Session):
        self.repo = repository.CashPaymentRepository(db)

    def get_payment(self, payment_id: int):
        payment = self.repo.get_by_id(payment_id)
        if not payment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Cash payment with id {payment_id} not found"
            )
        return payment

    def list_payments(self, filters: schemas.PaymentListFilter):
        return self.repo.get_all(filters)

