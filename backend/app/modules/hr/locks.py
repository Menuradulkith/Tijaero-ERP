"""Locks shared by everything that feeds payroll.

A payroll run reads attendance, no-pay leave, deductions, loans, commissions and salaries over several seconds.
Anything of those saved in between used to be lost (or used twice), so the run and its inputs exclude each other:

- ``payroll_inputs``     shared: many people may enter data at the same time, but not during a run;
- ``payroll_exclusive``  a run, or cancelling one: alone, whatever the month.

Lock order (keep it, or two requests can wait for each other): approval row -> payroll lock -> employee / document rows.
Both locks end with the transaction.
"""
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

_KEY = "hr-payroll-inputs"
_WAIT = "15s"   # a run of a large company can take longer than a user should wait


def _take(db: Session, function: str) -> None:
    try:
        db.execute(text(f"SET LOCAL lock_timeout = '{_WAIT}'"))
        db.execute(text(f"SELECT {function}(hashtext(:k))"), {"k": _KEY})
        db.execute(text("SET LOCAL lock_timeout TO DEFAULT"))
    except OperationalError as exc:
        db.rollback()
        if getattr(exc.orig, "sqlstate", None) != "55P03":   # lock_not_available
            raise
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Payroll is being processed right now. Try again in a minute.")


def payroll_inputs(db: Session) -> None:
    _take(db, "pg_advisory_xact_lock_shared")


def payroll_exclusive(db: Session) -> None:
    _take(db, "pg_advisory_xact_lock")


def lock_key(db: Session, key: str) -> None:
    """Serialise writers of the same thing (one employee's leave, one month's summary ...)."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": key})


def lock_approval(db: Session, approval_id: Optional[int]) -> None:
    """The approvals screen locks the approval row before the document, so the HR pages do too."""
    if approval_id:
        from app.modules.common.models import Approvals

        db.query(Approvals.id).filter(Approvals.id == approval_id).with_for_update().first()
