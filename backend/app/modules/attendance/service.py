"""Service layer for Attendance and Leaves."""
from __future__ import annotations

import calendar
from datetime import date, datetime, time, timedelta
from typing import List, Optional

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth.models import User
from app.core import timezone as tz
from app.modules.common.approval_service import (
    ApprovalType,
    approval_service,
)
from app.common.audit import log_audit
from app.modules.employees.models import Employee
from app.modules.hr.locks import lock_approval, payroll_inputs
from app.modules.hr.scope import employee_names, not_self
from app.common.site import MAIN_SITE

LIVE = ("active", "probation", "notice_period")


def _need_branch(actor: Optional[User], branch_code: Optional[str]) -> None:
    """Branch scope: a non-superuser only touches their own branches (no actor = internal call)."""
    if actor is None or actor.is_superuser or not branch_code:
        return
    if branch_code not in [b.branch_code for b in actor.branches]:
        raise HTTPException(status_code=403, detail=f"Access denied to branch: {branch_code}")


def _lock(db: Session, key: str) -> None:
    """Serialise concurrent writes for the same employee/day (released at transaction end)."""
    from sqlalchemy import text

    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": key})


def _branches_of(actor: Optional[User]) -> Optional[List[str]]:
    if actor is None or actor.is_superuser:
        return None
    return [b.branch_code for b in actor.branches]


def _run_batches(db: Session, start: date, end: date) -> list:
    """Payroll batches (not cancelled) of the months between two dates, oldest first."""
    from app.modules.hr.models import PayrollBatch

    months, d = [], date(start.year, start.month, 1)
    while d <= end:
        months.append(d.year * 100 + d.month)
        d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    rows = db.query(PayrollBatch).filter(PayrollBatch.status != "cancelled",
                                         (PayrollBatch.payroll_year * 100 + PayrollBatch.payroll_month).in_(months)).all()
    return sorted(rows, key=lambda b: (b.payroll_year, b.payroll_month))


def _payroll_open(db: Session, day: date) -> None:
    """Attendance feeds overtime, late cuts and absence, so the days a payroll run has paid are read-only.
    A run pays up to its cut-off (the day it was run); the rest of the month stays open and is paid by
    the next month's run, which then locks those days too."""
    from app.modules.hr.sl_payroll import attendance_cutoff

    batch = next(iter(_run_batches(db, day, day)), None)
    if not batch or day > attendance_cutoff(batch):
        # next month's run takes the days this month's run left open; it keeps them even if this month's is cancelled
        ny, nm = (day.year, day.month + 1) if day.month < 12 else (day.year + 1, 1)
        later = next(iter(_run_batches(db, date(ny, nm, 1), date(ny, nm, 1))), None)
        if not later or (not batch and not (later.attendance_from and later.attendance_from <= day)):
            return
        batch = later
    raise HTTPException(status_code=400, detail=f"Payroll {batch.batch_no} has already paid attendance up to "
                                                f"{attendance_cutoff(batch)}; that day can no longer change (cancel the batch first)")


def _unpaid(db: Session, leave_type: Optional[str]) -> bool:
    from app.modules.hr_core.models import HRLeaveType

    lt = db.query(HRLeaveType).filter(func.lower(HRLeaveType.code) == (leave_type or "").lower()).first()
    return lt is not None and not lt.is_paid

from . import schemas
from .models import Attendance, Leaves
from .repository import attendance_repo, leave_repo


# ─── helpers ───────────────────────────────────────────────────────────────────
def _resolve_employee_name(db: Session, employee_id: str) -> Optional[str]:
    emp = db.query(Employee).filter(Employee.employee_id == employee_id).first()
    if emp and emp.user:
        return f"{emp.user.first_name} {emp.user.last_name}".strip()
    return employee_id


def _attendance_status(att: Attendance) -> str:
    if att.leave_mins and att.leave_mins > 0:
        return "leave"
    if not att.check_in:
        return "absent"
    if att.late_mins and att.late_mins > 0:
        return "late"
    return "present"   # checked in (still working or finished the day)


def _home_branches(db: Session, codes) -> dict:
    """{employee code: the employee's own branch} in one query."""
    codes = {c for c in codes if c}
    if not codes:
        return {}
    return dict(db.query(Employee.employee_id, Employee.branch_code).filter(Employee.employee_id.in_(codes)).all())


def _to_attendance_response(db: Session, att: Attendance, name: Optional[str] = None,
                            homes: Optional[dict] = None) -> schemas.Attendance:
    home = (homes if homes is not None else _home_branches(db, [att.employee_id])).get(att.employee_id)
    payload = {
        "id": att.id,
        "employee_id": att.employee_id,
        "branch_code": att.branch_code,
        "date": att.date,
        "weekday": att.weekday,
        "check_in": att.check_in,
        "check_out": att.check_out,
        "work_mins": att.work_mins,
        "ot_mins": att.ot_mins,
        "full_attended_mins": att.full_attended_mins,
        "late_mins": att.late_mins,
        "early_mins": att.early_mins,
        "absent_mins": att.absent_mins,
        "leave_mins": att.leave_mins,
        "employee_name": name if name is not None else _resolve_employee_name(db, att.employee_id),
        "branch_name": att.branch_code,
        "status": _attendance_status(att),
        # Recording at another branch is allowed (relief / visiting staff) but shown as such
        "employee_branch_code": home,
        "other_branch": bool(home and att.branch_code and home != att.branch_code),
    }
    return schemas.Attendance(**payload)


def _to_leave_response(db: Session, lv: Leaves, name: Optional[str] = None) -> schemas.Leave:
    return schemas.Leave(
        id=lv.id,
        employee_id=lv.employee_id,
        leave_type=lv.leave_type or "other",
        from_date=lv.from_date,
        to_date=lv.to_date,
        leave_reason=lv.leave_reason,
        leave_duration=lv.leave_duration,
        leave_time=lv.leave_time or "FULL DAY",
        approval_id=lv.approval_id,
        status=lv.status or "pending",
        approved_by=lv.approved_by,
        approved_date=lv.approved_date,
        rejection_reason=lv.rejection_reason,
        employee_name=name if name is not None else _resolve_employee_name(db, lv.employee_id),
        created_at=lv.created_at,
    )


# ─── Attendance Service ────────────────────────────────────────────────────────
class AttendanceService:
    """Daily attendance: mark, check-in/out, list, summarize."""

    WORK_DAY_MINUTES = 480  # 8 hours
    LATE_GRACE_MINUTES = 10
    SCHEDULED_START = time(9, 0)
    SCHEDULED_END = time(17, 0)

    def __init__(self, db: Session):
        self.db = db

    # ---- creation -----------------------------------------------------------
    def _ensure_employee(self, employee_id: str) -> Employee:
        emp = self.db.query(Employee).filter(Employee.employee_id == employee_id).first()
        if not emp:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Employee {employee_id} not found",
            )
        return emp

    @staticmethod
    def _in_service(emp: Employee, day: date) -> None:
        from app.modules.hr_core.service import in_service

        if not in_service(emp):
            raise HTTPException(status_code=400, detail="This employee is no longer in service")
        if emp.last_working_date and day > emp.last_working_date:
            raise HTTPException(status_code=400, detail=f"The employee's last working day was {emp.last_working_date}")

    def _locked(self, attendance_id: int, actor: Optional[User]) -> Attendance:
        """The row, locked against a payroll run and against other edits of the same day, in the user's scope."""
        ref = self.db.query(Attendance.employee_id, Attendance.date).filter(Attendance.id == attendance_id).first()
        if ref:
            payroll_inputs(self.db)
            _lock(self.db, f"att-{ref.employee_id}-{ref.date}")
        att = self.db.query(Attendance).filter(Attendance.id == attendance_id).populate_existing().with_for_update().first() if ref else None
        if not att:
            raise HTTPException(status_code=404, detail="Attendance not found")
        _need_branch(actor, att.branch_code)
        _need_branch(actor, _home_branches(self.db, [att.employee_id]).get(att.employee_id))
        return att

    def _clock_only(self, actor: Optional[User], employee_id: str, day: date, at: Optional[time]) -> None:
        """People may clock themselves in and out now, not write their own hours (they are paid as overtime)."""
        now = tz.now()
        if day == now.date() and (at is None or abs(datetime.combine(day, at.replace(tzinfo=None)) - now.replace(tzinfo=None)) <= timedelta(minutes=5)):
            return
        not_self(self.db, actor, "enter other working hours", code=employee_id)

    def _save(self, att: Attendance, action: str, user_id: int, **changes) -> schemas.Attendance:
        self.db.add(att)
        self.db.flush()
        log_audit(self.db, user_id=user_id, action=action, entity_type="attendance", entity_id=att.id,
                  changes={"employee": att.employee_id, "date": str(att.date), **changes})
        self.db.commit()
        self.db.refresh(att)
        return _to_attendance_response(self.db, att)

    def _shift_params(self, employee: Optional[Employee]) -> dict:
        """Working hours of the employee's shift (default shift, then the built-in 9-5 as a last resort)."""
        from app.modules.hr_core.models import HRShift

        shift = None
        if employee is not None and employee.shift_id:
            shift = self.db.query(HRShift).filter(HRShift.id == employee.shift_id).first()
        if shift is None:
            shift = self.db.query(HRShift).filter(HRShift.is_default.is_(True), HRShift.active.is_(True)).first()
        if shift is None:
            return {"start": self.SCHEDULED_START, "end": self.SCHEDULED_END, "grace": self.LATE_GRACE_MINUTES, "work": self.WORK_DAY_MINUTES,
                    "break": 60, "half": 240}
        return {"start": shift.start_time, "end": shift.end_time, "grace": shift.grace_minutes, "work": shift.work_minutes,
                "break": shift.break_minutes or 0, "half": shift.half_day_minutes or 0}

    def _calc_minutes(self, check_in: Optional[time], check_out: Optional[time], employee: Optional[Employee] = None,
                      day: Optional[date] = None) -> dict:
        """Worked time is net of the shift break (taken on anything longer than a half day). Overtime is work beyond
        the shift's normal day; on a weekly off or holiday every worked minute is overtime and nobody is late or early."""
        sh = self._shift_params(employee)
        result = {"work_mins": 0, "late_mins": 0, "early_mins": 0, "ot_mins": 0, "full_attended_mins": 0}
        off_day = False
        if employee is not None and day is not None:
            from app.modules.hr_core.service import TimeService
            off_day = TimeService(self.db).is_non_working(employee, day) is not None
        if check_in and check_out:
            ci_mins = check_in.hour * 60 + check_in.minute
            co_mins = check_out.hour * 60 + check_out.minute
            if co_mins > ci_mins:
                span = co_mins - ci_mins
                worked = span - sh["break"] if span > max(sh["half"], sh["break"]) else span
                result["work_mins"] = worked
                result["full_attended_mins"] = span
                shift_span = (sh["end"].hour * 60 + sh["end"].minute) - (sh["start"].hour * 60 + sh["start"].minute)
                normal = min(sh["work"], max(0, shift_span - sh["break"])) or sh["work"]
                if off_day:
                    result["ot_mins"] = worked
                elif worked > normal:
                    result["ot_mins"] = worked - normal
        if off_day:
            return result
        if check_in:
            sched_start = sh["start"].hour * 60 + sh["start"].minute
            ci_mins = check_in.hour * 60 + check_in.minute
            if ci_mins > sched_start + sh["grace"]:
                result["late_mins"] = ci_mins - sched_start
        if check_out:
            sched_end = sh["end"].hour * 60 + sh["end"].minute
            co_mins = check_out.hour * 60 + check_out.minute
            if co_mins < sched_end:
                result["early_mins"] = sched_end - co_mins
        return result

    def check_in(self, data: schemas.AttendanceCheckIn, user_id: int, actor: Optional[User] = None) -> schemas.Attendance:
        day = data.date or tz.today()
        emp = self._ensure_employee(data.employee_id)
        self._in_service(emp, day)
        if emp.date_of_joining and day < emp.date_of_joining:
            raise HTTPException(status_code=400, detail="The date is before the employee joined")
        self._branch_ok(data.branch_code)
        _need_branch(actor, data.branch_code)
        _need_branch(actor, emp.branch_code)   # the employee's own branch too, not just the one on the record
        self._clock_only(actor, emp.employee_id, day, data.check_in)
        payroll_inputs(self.db)
        _lock(self.db, f"att-{data.employee_id}-{day}")
        _payroll_open(self.db, day)
        if data.check_in and day == tz.today() and datetime.combine(day, data.check_in) > tz.now() + timedelta(minutes=5):
            raise HTTPException(status_code=400, detail="Check-in time is in the future")
        check_in = data.check_in or tz.now().time()
        att = attendance_repo.get_by_employee_date(self.db, data.employee_id, day)
        if att and att.check_in:
            raise HTTPException(status_code=400, detail="Already checked in for today")
        if not att:
            att = Attendance(employee_id=data.employee_id, branch_code=data.branch_code, date=day, weekday=calendar.day_name[day.weekday()], created_by=user_id)
        for k, v in {"check_in": check_in, **self._calc_minutes(check_in, att.check_out, emp, day)}.items():
            setattr(att, k, v)
        return self._save(att, "check_in", user_id, check_in=str(check_in)[:8])

    def check_out(self, data: schemas.AttendanceCheckOut, user_id: int, actor: Optional[User] = None) -> schemas.Attendance:
        emp = self._ensure_employee(data.employee_id)
        day = data.date or tz.today()
        self._clock_only(actor, emp.employee_id, day, data.check_out)
        found = attendance_repo.get_by_employee_date(self.db, data.employee_id, day)
        if not found:
            raise HTTPException(status_code=404, detail="No check-in found for today")
        att = self._locked(found.id, actor)
        check_out = data.check_out or tz.now().time()
        _payroll_open(self.db, day)
        if not att.check_in:
            raise HTTPException(status_code=400, detail="Cannot check out without checking in")
        if check_out <= att.check_in:
            raise HTTPException(status_code=400, detail="Check-out must be after check-in")
        for k, v in {"check_out": check_out, **self._calc_minutes(att.check_in, check_out, emp, day)}.items():
            setattr(att, k, v)
        return self._save(att, "check_out", user_id, check_out=str(check_out)[:8])

    def _branch_ok(self, branch_code: str) -> None:
        from app.auth.models import Branch

        br = self.db.query(Branch).filter(Branch.branch_code == branch_code).first()
        if not br:
            raise HTTPException(status_code=404, detail=f"Branch '{branch_code}' not found")
        if not br.active:
            raise HTTPException(status_code=400, detail=f"Branch '{branch_code}' is inactive")

    def create(self, data: schemas.AttendanceCreate, actor: Optional[User] = None) -> schemas.Attendance:
        emp = self._ensure_employee(data.employee_id)
        self._in_service(emp, data.date)
        if emp.date_of_joining and data.date < emp.date_of_joining:
            raise HTTPException(status_code=400, detail="The date is before the employee joined")
        self._branch_ok(data.branch_code)
        _need_branch(actor, data.branch_code)
        _need_branch(actor, emp.branch_code)
        not_self(self.db, actor, "enter working hours", code=emp.employee_id)
        payroll_inputs(self.db)
        _lock(self.db, f"att-{data.employee_id}-{data.date}")
        _payroll_open(self.db, data.date)
        existing = attendance_repo.get_by_employee_date(self.db, data.employee_id, data.date)
        if existing:
            raise HTTPException(status_code=400, detail="Attendance already recorded for this date")
        payload = {
            "employee_id": data.employee_id, "branch_code": data.branch_code, "date": data.date,
            "weekday": calendar.day_name[data.date.weekday()], "check_in": data.check_in, "check_out": data.check_out,
            "leave_mins": data.leave_mins, "absent_mins": data.absent_mins,
            **self._calc_minutes(data.check_in, data.check_out, emp, data.date),
        }
        user_id = actor.id if actor else 0
        return self._save(Attendance(**payload, created_by=user_id), "create", user_id, check_in=str(data.check_in), check_out=str(data.check_out))

    def update(self, attendance_id: int, data: schemas.AttendanceUpdate, actor: Optional[User] = None) -> schemas.Attendance:
        att = self._locked(attendance_id, actor)
        not_self(self.db, actor, "change working hours", code=att.employee_id)
        _payroll_open(self.db, att.date)
        update_data = data.model_dump(exclude_unset=True)
        for k in ("leave_mins", "absent_mins"):
            if k in update_data and update_data[k] is None:
                update_data[k] = 0
        # If check_in/check_out changed, recalc metrics
        if "check_in" in update_data or "check_out" in update_data:
            ci = update_data.get("check_in", att.check_in)
            co = update_data.get("check_out", att.check_out)
            if co and ci and co <= ci:
                raise HTTPException(status_code=400, detail="Check-out must be after check-in")
            if co and not ci:
                raise HTTPException(status_code=400, detail="Check-out needs a check-in")
            metrics = self._calc_minutes(ci, co, att.employee, att.date)
            update_data.update(metrics)
        # set directly: an explicit null clears the time (the repository's update skips None values)
        before = {k: str(getattr(att, k)) for k in data.model_fields_set}
        for k, v in update_data.items():
            setattr(att, k, v)
        changes = {k: [before[k], str(getattr(att, k))] for k in before if before[k] != str(getattr(att, k))}
        return self._save(att, "update", actor.id if actor else 0, **changes)

    def delete(self, attendance_id: int, actor: Optional[User] = None) -> None:
        att = self._locked(attendance_id, actor)
        not_self(self.db, actor, "remove working hours", code=att.employee_id)
        _payroll_open(self.db, att.date)
        log_audit(self.db, user_id=actor.id if actor else 0, action="delete", entity_type="attendance", entity_id=att.id,
                  changes={"employee": att.employee_id, "date": str(att.date), "check_in": str(att.check_in), "check_out": str(att.check_out)})
        attendance_repo.delete(self.db, att)

    def get(self, attendance_id: int, actor: Optional[User] = None) -> schemas.Attendance:
        att = attendance_repo.get(self.db, attendance_id)
        if att:
            _need_branch(actor, att.branch_code)
        if not att:
            raise HTTPException(status_code=404, detail="Attendance not found")
        return _to_attendance_response(self.db, att)

    def list(self, filters: schemas.AttendanceFilter, actor: Optional[User] = None) -> List[schemas.Attendance]:
        if filters.branch_code:
            _need_branch(actor, filters.branch_code)
        rows = attendance_repo.list(
            self.db,
            employee_id=filters.employee_id,
            branch_code=filters.branch_code,
            date_from=filters.date_from,
            date_to=filters.date_to,
            skip=filters.skip,
            limit=filters.limit,
            allowed_branches=_branches_of(actor),
        )
        names = employee_names(self.db, [r.employee_id for r in rows])   # one query, not two per row
        homes = _home_branches(self.db, [r.employee_id for r in rows])
        return [_to_attendance_response(self.db, r, names.get(r.employee_id, r.employee_id), homes) for r in rows]

    def summary(
        self,
        date_from: date,
        date_to: date,
        employee_id: Optional[str] = None,
        branch_code: Optional[str] = None,
        actor: Optional[User] = None,
    ) -> schemas.AttendanceSummary:
        if date_to < date_from or (date_to - date_from).days > 400:
            raise HTTPException(status_code=400, detail="Choose a period of at most 400 days, ending after it starts")
        if branch_code:
            _need_branch(actor, branch_code)
        from sqlalchemy import case, func

        leave = func.coalesce(Attendance.leave_mins, 0)

        def count_if(cond):
            return func.coalesce(func.sum(case((cond, 1), else_=0)), 0)

        # One aggregate query instead of loading every row of the period into Python.
        total_records, total_present, total_absent, total_late, total_leave, total_work_mins, total_ot_mins = attendance_repo.filtered(
            self.db.query(
                func.count(Attendance.id),
                count_if(Attendance.check_in.isnot(None) & (leave == 0)),
                count_if(Attendance.check_in.is_(None) & (leave == 0)),
                count_if(func.coalesce(Attendance.late_mins, 0) > 0),
                count_if(leave > 0),
                func.coalesce(func.sum(Attendance.work_mins), 0),
                func.coalesce(func.sum(Attendance.ot_mins), 0),
            ),
            employee_id=employee_id,
            branch_code=branch_code,
            date_from=date_from,
            date_to=date_to,
            allowed_branches=_branches_of(actor),
        ).one()
        return schemas.AttendanceSummary(
            period_from=date_from,
            period_to=date_to,
            total_records=total_records,
            total_present=total_present,
            total_absent=total_absent,
            total_late=total_late,
            total_leave=total_leave,
            total_work_hours=round(float(total_work_mins) / 60.0, 2),
            total_ot_hours=round(float(total_ot_mins) / 60.0, 2),
        )


# ─── Leaves Service ────────────────────────────────────────────────────────────
class LeaveService:
    DEFAULT_ANNUAL = 14
    DEFAULT_CASUAL = 7
    DEFAULT_MEDICAL = 7

    def __init__(self, db: Session):
        self.db = db

    def _ensure_employee(self, employee_id: str) -> Employee:
        emp = self.db.query(Employee).filter(Employee.employee_id == employee_id).first()
        if not emp:
            raise HTTPException(status_code=404, detail=f"Employee {employee_id} not found")
        return emp

    def _locked(self, leave_id: int, actor: Optional[User]) -> Leaves:
        """The leave as it is now, locked against approval, other edits and a payroll run, in the user's scope."""
        ref = self.db.query(Leaves.employee_id, Leaves.approval_id).filter(Leaves.id == leave_id).first()
        if ref:
            lock_approval(self.db, ref.approval_id)
            payroll_inputs(self.db)
            _lock(self.db, f"leave-{ref.employee_id}")
        leave = self.db.query(Leaves).filter(Leaves.id == leave_id).populate_existing().with_for_update().first() if ref else None
        if not leave:
            raise HTTPException(status_code=404, detail="Leave not found")
        self._scope_leave(leave, actor)
        return leave

    def _log(self, leave: Leaves, action: str, user_id: int, **changes) -> None:
        log_audit(self.db, user_id=user_id, action=action, entity_type="leave", entity_id=leave.id,
                  changes={"employee": leave.employee_id, "from": str(leave.from_date), "to": str(leave.to_date), **changes})

    def create(self, data: schemas.LeaveCreate, user_id: int, actor: Optional[User] = None) -> schemas.Leave:
        from app.modules.hr_core.service import LeavePolicyService

        emp = self._ensure_employee(data.employee_id)
        _need_branch(actor, emp.branch_code)
        payroll_inputs(self.db)
        _lock(self.db, f"leave-{data.employee_id}")
        if data.to_date < data.from_date:
            raise HTTPException(status_code=400, detail="to_date must be on or after from_date")
        # leave type, balance, overlap, half-day, working-day count ... (see LeavePolicyService)
        lt = LeavePolicyService(self.db).validate_application(emp, data.leave_type, data.from_date, data.to_date, data.leave_duration, data.leave_time)
        self._nopay_open(lt.code, data.from_date, data.to_date)

        leave = Leaves(
            employee_id=data.employee_id,
            leave_type=lt.code,
            from_date=data.from_date,
            to_date=data.to_date,
            leave_reason=data.leave_reason,
            leave_duration=data.leave_duration,
            leave_time=data.leave_time,
            status="draft",  # submit() sends it for approval
            created_by=user_id,
            created_at=tz.now(),
        )
        self.db.add(leave)
        self.db.commit()
        self.db.refresh(leave)
        return _to_leave_response(self.db, leave)

    def _request_approval(self, leave: Leaves, user_id: int) -> None:
        leave.approval_id = approval_service.create_approval_request(
            db=self.db,
            approval_type=ApprovalType.LEAVE,
            reference_id=leave.id,
            reference_no=f"LV-{leave.id}",
            branch_code=MAIN_SITE,  # leave is not branch-bound
            requested_by=user_id,
            remarks=f"Leave request: {leave.leave_type} ({leave.leave_duration}d)",
        ).id
        leave.status = "pending"
        leave.approved_by = leave.approved_date = leave.rejection_reason = None

    def submit(self, leave_id: int, actor: User) -> schemas.Leave:
        """Send a draft for approval. The leave rules are checked again: other leave may have been booked since it was saved."""
        from app.modules.hr_core.service import LeavePolicyService

        leave = self._locked(leave_id, actor)
        if leave.status != "draft":
            raise HTTPException(status_code=400, detail=f"Only a draft can be submitted for approval (this leave is {leave.status})")
        LeavePolicyService(self.db).validate_application(
            self._ensure_employee(leave.employee_id), leave.leave_type, leave.from_date, leave.to_date, float(leave.leave_duration),
            leave.leave_time, ignore_leave_id=leave.id)
        self._nopay_open(leave.leave_type, leave.from_date, leave.to_date)
        self._request_approval(leave, actor.id)
        self._log(leave, "submit", actor.id)
        self.db.commit()
        self.db.refresh(leave)
        return _to_leave_response(self.db, leave)

    def update(self, leave_id: int, data: schemas.LeaveUpdate, actor: Optional[User] = None) -> schemas.Leave:
        leave = self._locked(leave_id, actor)
        if leave.status not in ("draft", "pending", "rejected", None):
            raise HTTPException(status_code=400, detail="Cannot edit a processed leave request")
        update_data = data.model_dump(exclude_unset=True)
        from app.modules.hr_core.service import LeavePolicyService

        merged = {
            "leave_type": update_data.get("leave_type", leave.leave_type), "from_date": update_data.get("from_date", leave.from_date),
            "to_date": update_data.get("to_date", leave.to_date), "leave_duration": update_data.get("leave_duration", leave.leave_duration),
            "leave_time": update_data.get("leave_time", leave.leave_time),
        }
        if merged["to_date"] < merged["from_date"]:
            raise HTTPException(status_code=400, detail="to_date must be on or after from_date")
        emp = self._ensure_employee(leave.employee_id)
        lt = LeavePolicyService(self.db).validate_application(
            emp, merged["leave_type"], merged["from_date"], merged["to_date"], float(merged["leave_duration"]), merged["leave_time"], ignore_leave_id=leave.id)
        self._nopay_open(lt.code, merged["from_date"], merged["to_date"])
        update_data["leave_type"] = lt.code
        self._log(leave, "update", actor.id if actor else 0, new={k: str(v) for k, v in update_data.items() if v is not None})
        if leave.status == "rejected":  # corrected: it goes for approval again by itself
            for key, value in update_data.items():
                setattr(leave, key, value)
            self._request_approval(leave, actor.id if actor else 0)
        leave_repo.update(self.db, leave, **update_data)
        return _to_leave_response(self.db, leave)

    def _nopay_open(self, leave_type: Optional[str], start: date, end: date) -> None:
        """No-pay leave is deducted by the payroll run, so a month that has already been run cannot take more."""
        if not _unpaid(self.db, leave_type):
            return
        batch = next(iter(_run_batches(self.db, start, end)), None)
        if batch:
            raise HTTPException(status_code=400, detail=f"Payroll {batch.batch_no} has already been run for {batch.payroll_year}-{batch.payroll_month:02d}, "
                                                        "so this no-pay leave would never be deducted; cancel the batch first or record a salary deduction")

    def _scope_leave(self, leave: Leaves, actor: Optional[User]) -> None:
        emp = self.db.query(Employee).filter(Employee.employee_id == leave.employee_id).first()
        _need_branch(actor, emp.branch_code if emp else None)

    def get(self, leave_id: int, actor: Optional[User] = None) -> schemas.Leave:
        leave = leave_repo.get(self.db, leave_id)
        if not leave:
            raise HTTPException(status_code=404, detail="Leave not found")
        self._scope_leave(leave, actor)
        return _to_leave_response(self.db, leave)

    def list(self, filters: schemas.LeaveFilter, actor: Optional[User] = None) -> List[schemas.Leave]:
        leaves = leave_repo.list(
            self.db,
            employee_id=filters.employee_id,
            leave_type=filters.leave_type,
            date_from=filters.date_from,
            date_to=filters.date_to,
            skip=filters.skip,
            limit=filters.limit,
            status=filters.status,
            allowed_branches=_branches_of(actor),
        )
        names = employee_names(self.db, [lv.employee_id for lv in leaves])
        return [_to_leave_response(self.db, lv, names.get(lv.employee_id, lv.employee_id)) for lv in leaves]

    def approve(self, leave_id: int, data: schemas.LeaveApprove, approver_id: int, actor: Optional[User] = None) -> schemas.Leave:
        leave = self._locked(leave_id, actor)
        if leave.status != "pending":
            raise HTTPException(status_code=400, detail="Only pending leave can be approved")
        applicant = self.db.query(Employee).filter(Employee.employee_id == leave.employee_id).first()
        approver = self.db.query(User).filter(User.id == approver_id).first()
        if applicant and applicant.user_id == approver_id and not (approver and approver.is_superuser):
            raise HTTPException(status_code=400, detail="You cannot approve your own leave request")
        self._nopay_open(leave.leave_type, leave.from_date, leave.to_date)
        if leave.approval_id:
            approval_service.approve(
                db=self.db,
                approval_id=leave.approval_id,
                approved_by=approver_id,
                remarks=data.remarks,
            )
        leave.status = "approved"
        leave.approved_by = approver_id
        leave.approved_date = tz.now()
        self._log(leave, "approve", approver_id, days=leave.leave_duration)
        self.db.commit()
        self.db.refresh(leave)
        return _to_leave_response(self.db, leave)

    def reject(self, leave_id: int, data: schemas.LeaveReject, approver_id: int, actor: Optional[User] = None) -> schemas.Leave:
        leave = self._locked(leave_id, actor)
        if leave.status != "pending":
            raise HTTPException(status_code=400, detail="Only pending leave can be rejected")
        if leave.approval_id:
            approval_service.reject(
                db=self.db,
                approval_id=leave.approval_id,
                rejected_by=approver_id,
                remarks=data.rejection_reason,
            )
        leave.status = "rejected"
        leave.approved_by = approver_id
        leave.approved_date = tz.now()
        leave.rejection_reason = data.rejection_reason
        self._log(leave, "reject", approver_id, reason=data.rejection_reason)
        self.db.commit()
        self.db.refresh(leave)
        return _to_leave_response(self.db, leave)

    def cancel(self, leave_id: int, data: schemas.LeaveReject, actor: User) -> schemas.Leave:
        """Cancel approved leave (plans changed, or entered wrongly): the days go back to the balance.
        No-pay leave in a month whose payroll has been run cannot be cancelled any more."""
        leave = self._locked(leave_id, actor)
        if leave.status != "approved":
            raise HTTPException(status_code=400, detail="Only approved leave can be cancelled; pending leave can be rejected or deleted")
        if _unpaid(self.db, leave.leave_type):
            for batch in _run_batches(self.db, leave.from_date, leave.to_date):
                if leave.approved_date and batch.created_at and leave.approved_date > batch.created_at:
                    continue   # approved after that run, so it was never deducted: cancelling it is fine
                raise HTTPException(status_code=400, detail=f"Payroll {batch.batch_no} for {batch.payroll_year}-{batch.payroll_month:02d} "
                                                            "already deducted this no-pay leave")
        leave.status = "cancelled"
        leave.rejection_reason = f"Cancelled: {data.rejection_reason}"
        self._log(leave, "cancel", actor.id, reason=data.rejection_reason)
        self.db.commit()
        self.db.refresh(leave)
        return _to_leave_response(self.db, leave)

    def delete(self, leave_id: int, actor: Optional[User] = None) -> None:
        leave = self._locked(leave_id, actor)
        if leave.status == "approved":
            raise HTTPException(status_code=400, detail="Cannot delete an approved leave")
        if leave.approval_id and leave.status == "pending":
            # close its approval request too, so it does not stay in the approvers' queue
            from app.modules.common.approval_service import ApprovalStatus
            from app.modules.common.models import Approvals
            approval = self.db.query(Approvals).filter(Approvals.id == leave.approval_id).with_for_update().first()
            if approval and approval.status == ApprovalStatus.PENDING:
                approval.status = ApprovalStatus.CANCELLED
                approval.status_changed_by = actor.id if actor else None
                approval.remark = "Leave request deleted"
        self._log(leave, "delete", actor.id if actor else 0, status=leave.status)
        leave_repo.delete(self.db, leave)

    def balance(self, employee_id: str, year: Optional[int] = None) -> schemas.LeaveBalance:
        from app.modules.hr_core.service import LeavePolicyService

        emp = self._ensure_employee(employee_id)
        target_year = year or tz.today().year
        rows = {b["code"]: b for b in LeavePolicyService(self.db).balances(emp, target_year)}

        def pick(code: str, default_total: int):
            b = rows.get(code)
            if not b:
                return default_total, 0.0, float(default_total)
            return b["total"], b["used"], max(0.0, b["balance"])

        a_t, a_u, a_r = pick("annual", self.DEFAULT_ANNUAL)
        c_t, c_u, c_r = pick("casual", self.DEFAULT_CASUAL)
        m_t, m_u, m_r = pick("medical", self.DEFAULT_MEDICAL)
        return schemas.LeaveBalance(
            employee_id=employee_id,
            employee_name=_resolve_employee_name(self.db, employee_id),
            annual_total=a_t, annual_used=a_u, annual_remaining=a_r,
            casual_total=c_t, casual_used=c_u, casual_remaining=c_r,
            medical_total=m_t, medical_used=m_u, medical_remaining=m_r,
            year=target_year,
            types=list(rows.values()),
        )
