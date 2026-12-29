"""Shared guards for documents that move money.

* ``serialize``      one request at a time per key, until the caller's transaction ends.
* ``refuse_repeat``  a double click (or a resent request) must not record the same document twice.
* ``changed_by``     who edited a document: an editor is a maker, so they can't be its checker.
* ``refuse_maker``   maker-checker rule in one place (superusers are exempt).

Lock order, to keep requests from waiting on each other in a circle: the ``serialize`` keys of a document
first, then its own row, then the rows it pays from or settles, then the number sequences.
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any, Iterable, Mapping, Optional

from fastapi import HTTPException, status
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import timezone as tz

REPEAT_WINDOW = timedelta(minutes=1)
# Changes to the chart of accounts run one at a time: the code, parent and heading checks read other accounts.
COA_LOCK = "chart-of-accounts"


def serialize(db: Session, *key: Any) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": ":".join(str(k) for k in key)})


def _booking(lines: Iterable) -> list:
    return sorted((ln.account_id, Decimal(ln.debit_amount or 0), Decimal(ln.credit_amount or 0)) for ln in lines)


def refuse_repeat(db: Session, model, what: str, values: Mapping[str, Any], *live, lines: Optional[Iterable] = None) -> None:
    """400 when an identical ``model`` row was recorded less than a minute ago.

    ``values`` are the fields the user typed (None matches empty); ``live`` are extra conditions, e.g. "not
    cancelled"; ``lines`` (journals) must book the same accounts and amounts too. Call it before the row is written: the lock makes a parallel copy wait and then see this one."""
    serialize(db, "repeat", model.__tablename__, repr(sorted((k, str(v)) for k, v in values.items())))
    query = db.query(model).filter(model.created_at >= tz.now() - REPEAT_WINDOW, *live)
    for name, value in values.items():
        column = getattr(model, name)
        query = query.filter(column.is_(None) if value is None else column == value)
    if any(lines is None or _booking(row.lines) == _booking(lines) for row in query.all()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"This {what} was just recorded; check the list before adding it again.",
        )


def changed_by(db: Session, entity_type: str, entity_id: int, user_id: Optional[int]) -> bool:
    from app.common.audit import AuditLog

    return user_id is not None and db.query(AuditLog.id).filter(
        AuditLog.entity_type == entity_type, AuditLog.entity_id == entity_id,
        AuditLog.action == "update", AuditLog.user_id == user_id,
    ).first() is not None


def refuse_maker(user, *makers: Optional[int], detail: str) -> None:
    """403 when ``user`` is one of the people who made the document."""
    if user is not None and not getattr(user, "is_superuser", False) and user.id in makers:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)
