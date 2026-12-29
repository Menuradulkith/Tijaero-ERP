"""
Day-End Reconciliation & GL Posting-Failure services.

* :class:`ReconciliationService` answers one question for a date/branch — *do
  the books balance?* — by combining a trial-balance check, a cashbook ↔ GL
  cash/bank reconciliation, and a posting-health check (no pending failures,
  no unposted journal entries).

* :class:`GLPostingFailureService` lists the transactional-outbox rows written
  when an automatic GL posting could not complete, and retries them through the
  central :class:`GLPostingService`.
"""

from datetime import date, datetime, time
from decimal import Decimal
from typing import List, Optional, Tuple

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from . import accounting_schemas as schemas
from .accounting_models import (
    ChartOfAccounts,
    GeneralLedger,
    GLPostingFailure,
    JournalEntry,
)
from .gl_posting_service import GLPostingService
from .posting_rules import PostingRuleResolver
from .models import CashbookEntryRecord

CASH_ACCOUNT_CODE = "1010"
BANK_ACCOUNT_CODE = "1020"
CHEQUES_IN_HAND_ACCOUNT_CODE = "1040"
TOLERANCE = Decimal("0.01")


class ReconciliationService:
    def __init__(self, db: Session):
        self.db = db

    def day_end(
        self, reconciliation_date: date, branch_code: Optional[str] = None, branch_codes: Optional[List[str]] = None,
    ) -> schemas.DayEndReconciliationResponse:
        """One branch, a branch-limited user's branches together (``branch_codes``), or the whole company."""
        scope = [branch_code] if branch_code else branch_codes
        discrepancies: List[str] = []
        warnings: List[str] = []

        # 1. Trial balance for the day -------------------------------------------------
        gl_q = self.db.query(
            func.coalesce(func.sum(GeneralLedger.debit_amount), 0),
            func.coalesce(func.sum(GeneralLedger.credit_amount), 0),
        ).filter(GeneralLedger.posting_date == reconciliation_date)
        if scope is not None:
            gl_q = gl_q.filter(GeneralLedger.branch_code.in_(scope))
        gl_debit, gl_credit = gl_q.first()
        gl_total_debit = Decimal(str(gl_debit or 0))
        gl_total_credit = Decimal(str(gl_credit or 0))
        trial_balanced = abs(gl_total_debit - gl_total_credit) <= TOLERANCE
        if not trial_balanced:
            discrepancies.append(
                f"Today's entries do not add up: one side is Rs. {abs(gl_total_debit - gl_total_credit):,.2f} "
                f"more than the other (Rs. {gl_total_debit:,.2f} vs Rs. {gl_total_credit:,.2f})."
            )

        # 2. Cash / bank reconciliation ------------------------------------------------
        # The same accounts the cashbook is written from: 1010/1020/1040 plus any
        # account a CASH / BANK / CHEQUES_IN_HAND posting rule points to.
        by_method: dict = {}
        for code, method in PostingRuleResolver(self.db).cashbook_accounts().items():
            by_method.setdefault(method, []).append(code)
        gl_cash_movement = self._gl_account_movement(by_method.get("Cash", [CASH_ACCOUNT_CODE]), reconciliation_date, scope)
        gl_bank_movement = self._gl_account_movement(by_method.get("Bank Transfer", [BANK_ACCOUNT_CODE]), reconciliation_date, scope)
        # cheques taken on sales sit in 1040 until deposited; the cashbook counts them as money in on the day
        gl_cheque_movement = self._gl_account_movement(by_method.get("Cheque", [CHEQUES_IN_HAND_ACCOUNT_CODE]), reconciliation_date, scope)
        gl_cash_bank_net = gl_cash_movement + gl_bank_movement + gl_cheque_movement

        cb_in, cb_out, cb_deposits = self._cashbook_movement(reconciliation_date, scope)
        cashbook_net = cb_in - cb_out

        # Identity holds whether or not bank deposits are posted as 1010↔1020 transfers.
        expected = cashbook_net + cb_deposits
        cash_difference = gl_cash_bank_net - expected
        cash_reconciled = abs(cash_difference) <= TOLERANCE
        if not cash_reconciled:
            # Direction-aware hint: say which side is missing the movement.
            if cash_difference > 0:
                hint = (
                    "A payment is probably in the ledger but missing from the cashbook."
                )
            else:
                hint = (
                    "A payment is probably in the cashbook but was not posted to the "
                    "ledger (see Posting Failures)."
                )
            discrepancies.append(
                f"Cash and bank do not reconcile with the cashbook: "
                f"ledger says Rs. {gl_cash_bank_net:,.2f}, cashbook says Rs. {expected:,.2f} "
                f"(difference Rs. {cash_difference:,.2f}). {hint}"
            )

        # 3. Posting health ------------------------------------------------------------
        pf_q = self.db.query(func.count(GLPostingFailure.id)).filter(
            GLPostingFailure.status == "pending"
        )
        if scope is not None:
            pf_q = pf_q.filter(GLPostingFailure.branch_code.in_(scope))
        posting_failures_pending = int(pf_q.scalar() or 0)
        if posting_failures_pending:
            discrepancies.append(
                f"{posting_failures_pending} automatic posting(s) failed and need a "
                f"retry (Posting Failures). They may be from earlier days."
            )

        je_base = self.db.query(func.count(JournalEntry.id)).filter(
            JournalEntry.entry_date == reconciliation_date
        )
        if scope is not None:
            je_base = je_base.filter(JournalEntry.branch_code.in_(scope))
        unposted_je_count = int(
            je_base.filter(
                JournalEntry.status.notin_(["posted", "reversed"])
            ).scalar()
            or 0
        )
        submitted_je_count = int(
            je_base.filter(JournalEntry.status == "submitted").scalar() or 0
        )
        if unposted_je_count:
            warnings.append(
                f"{unposted_je_count} journal entry(ies) dated this day are not yet posted."
            )

        is_balanced = (
            trial_balanced
            and cash_reconciled
            and posting_failures_pending == 0
            and unposted_je_count == 0
        )

        return schemas.DayEndReconciliationResponse(
            reconciliation_date=reconciliation_date,
            branch_code=branch_code,
            gl_total_debit=gl_total_debit,
            gl_total_credit=gl_total_credit,
            trial_balanced=trial_balanced,
            gl_cash_movement=gl_cash_movement,
            gl_bank_movement=gl_bank_movement,
            gl_cash_bank_net=gl_cash_bank_net,
            cashbook_money_in=cb_in,
            cashbook_money_out=cb_out,
            cashbook_net=cashbook_net,
            cashbook_bank_deposits=cb_deposits,
            cash_reconciled=cash_reconciled,
            cash_difference=cash_difference,
            posting_failures_pending=posting_failures_pending,
            unposted_je_count=unposted_je_count,
            submitted_je_count=submitted_je_count,
            is_balanced=is_balanced,
            discrepancies=discrepancies,
            warnings=warnings,
        )

    # ─── Helpers ──────────────────────────────────────────────────────────
    def _gl_account_movement(
        self, account_codes: List[str], on_date: date, scope: Optional[List[str]]
    ) -> Decimal:
        """Net (debit - credit) movement on the given accounts for the day."""
        q = (
            self.db.query(
                func.coalesce(func.sum(GeneralLedger.debit_amount), 0)
                - func.coalesce(func.sum(GeneralLedger.credit_amount), 0)
            )
            .join(ChartOfAccounts, GeneralLedger.account_id == ChartOfAccounts.id)
            .filter(
                ChartOfAccounts.account_code.in_(account_codes),
                GeneralLedger.posting_date == on_date,
            )
        )
        if scope is not None:
            q = q.filter(GeneralLedger.branch_code.in_(scope))
        return Decimal(str(q.scalar() or 0))

    def _cashbook_movement(
        self, on_date: date, scope: Optional[List[str]]
    ) -> Tuple[Decimal, Decimal, Decimal]:
        """Return (money_in, money_out, bank_deposit_out) for the day."""
        start = datetime.combine(on_date, time.min)
        end = datetime.combine(on_date, time.max)

        q = self.db.query(
            func.coalesce(func.sum(CashbookEntryRecord.money_in), 0),
            func.coalesce(func.sum(CashbookEntryRecord.money_out), 0),
        ).filter(
            CashbookEntryRecord.transaction_date >= start,
            CashbookEntryRecord.transaction_date <= end,
        )
        if scope is not None:
            q = q.filter(CashbookEntryRecord.branch_code.in_(scope))
        money_in, money_out = q.first()

        dep_q = self.db.query(
            func.coalesce(func.sum(CashbookEntryRecord.money_out), 0)
        ).filter(
            CashbookEntryRecord.transaction_date >= start,
            CashbookEntryRecord.transaction_date <= end,
            CashbookEntryRecord.entry_type == "bank_deposit",
        )
        if scope is not None:
            dep_q = dep_q.filter(CashbookEntryRecord.branch_code.in_(scope))
        deposits = dep_q.scalar() or 0

        return (
            Decimal(str(money_in or 0)),
            Decimal(str(money_out or 0)),
            Decimal(str(deposits or 0)),
        )


class GLPostingFailureService:
    def __init__(self, db: Session):
        self.db = db

    def list_failures(
        self,
        status: Optional[str] = None,
        source_module: Optional[str] = None,
        branch_code: Optional[str] = None,
        skip: int = 0,
        limit: int = 100,
        branch_codes: Optional[List[str]] = None,
    ) -> schemas.GLPostingFailureListResponse:
        """``branch_codes`` (None = all) limits rows to those branches plus company-wide ones."""
        q = self.db.query(GLPostingFailure)
        scope = None
        if branch_codes is not None:
            scope = or_(GLPostingFailure.branch_code.is_(None), GLPostingFailure.branch_code.in_(branch_codes))
            q = q.filter(scope)
        if status:
            q = q.filter(GLPostingFailure.status == status)
        if source_module:
            q = q.filter(GLPostingFailure.source_module == source_module)
        if branch_code:
            q = q.filter(GLPostingFailure.branch_code == branch_code)

        total = q.count()
        pending_q = self.db.query(func.count(GLPostingFailure.id)).filter(GLPostingFailure.status == "pending")
        if scope is not None:
            pending_q = pending_q.filter(scope)
        pending_count = pending_q.scalar() or 0
        rows = (
            q.order_by(GLPostingFailure.last_attempt_at.desc(), GLPostingFailure.id.desc())
            .offset(skip)
            .limit(limit)
            .all()
        )
        items = [schemas.GLPostingFailureResponse.model_validate(r) for r in rows]
        return schemas.GLPostingFailureListResponse(
            items=items, total=total, pending_count=int(pending_count)
        )

    def retry(self, failure_id: int, user_id: int) -> schemas.RetryPostingFailureResponse:
        if self.db.query(GLPostingFailure.id).filter(GLPostingFailure.id == failure_id).first() is None:
            from fastapi import HTTPException, status as http_status

            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Posting failure {failure_id} not found",
            )
        result = GLPostingService(self.db).retry_failure(failure_id, user_id)
        je_no = (
            result.journal_entry.journal_entry_no
            if result.journal_entry is not None
            else None
        )
        status = "resolved" if result.status in ("posted", "skipped_duplicate") else "failed"
        return schemas.RetryPostingFailureResponse(
            failure_id=failure_id,
            status=status,
            journal_entry_no=je_no,
            error_code=result.error_code,
            error_message=result.error_message,
        )

    def ignore(self, failure_id: int, user_id: int) -> schemas.GLPostingFailureResponse:
        from app.core import timezone as tz

        failure = (
            self.db.query(GLPostingFailure)
            .filter(GLPostingFailure.id == failure_id)
            .with_for_update()
            .first()
        )
        from fastapi import HTTPException, status as http_status

        if failure is None:

            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Posting failure {failure_id} not found",
            )
        if failure.status != "pending":
            raise HTTPException(status_code=http_status.HTTP_400_BAD_REQUEST, detail=f"This posting is already {failure.status}.")
        failure.status = "ignored"
        from app.common.audit import log_audit

        # The document stays out of the ledger for good: keep who decided that.
        log_audit(self.db, user_id=user_id or 0, action="ignore", entity_type="gl_posting_failure", entity_id=failure.id,
                  changes={"reference": f"{failure.reference_type} #{failure.reference_id}", "reference_no": failure.reference_no})
        failure.resolved_at = tz.now()
        failure.resolved_by = user_id
        self.db.commit()
        self.db.refresh(failure)
        return schemas.GLPostingFailureResponse.model_validate(failure)
