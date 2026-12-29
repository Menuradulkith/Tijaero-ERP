"""Sri Lankan payroll rules: payroll settings, allowance lines, effective-dated salary revisions,
attendance totals for overtime / late cuts, statutory returns (EPF Form C, ETF R4, APIT schedule),
the bank salary-transfer file and the final settlement (gratuity) on separation."""
import calendar
import csv
import io
from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional

from fastapi import HTTPException, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from app.auth.models import User
from app.common.audit import log_audit
from app.utils.csv_export import csv_safe
from app.core import timezone as tz
from app.modules.attendance.models import Attendance
from app.modules.employees.models import Employee, EmployeePayroll, EmployeeSalaryProfile, EmployeesAssets, SalaryRevision

from . import inputs
from .models import HREmployeeLoan, HRPayrollSettings, PayrollBatch

ZERO = Decimal("0")


def q2(v) -> Decimal:
    return Decimal(v).quantize(Decimal("0.01"))


# ─────────────────────────────── settings ───────────────────────────────
def payroll_settings(db: Session) -> HRPayrollSettings:
    row = db.query(HRPayrollSettings).order_by(HRPayrollSettings.id).first()
    if not row:
        from sqlalchemy.dialects.postgresql import insert
        db.execute(insert(HRPayrollSettings).values(id=1).on_conflict_do_nothing())   # two first requests at once
        row = db.query(HRPayrollSettings).order_by(HRPayrollSettings.id).first()
    return row


def update_payroll_settings(db: Session, data: inputs.PayrollSettingsIn, user_id: int) -> HRPayrollSettings:
    from .locks import payroll_inputs
    payroll_inputs(db)   # one run, one set of rates
    row = payroll_settings(db)
    changes = {}
    for key, value in data.model_dump().items():
        if getattr(row, key) != value:
            changes[key] = [str(getattr(row, key)), str(value)]
            setattr(row, key, value)
    row.updated_by = user_id
    if changes:
        log_audit(db, user_id=user_id, action="update", entity_type="hr_payroll_settings", entity_id=row.id, changes=changes)
    db.commit()
    db.refresh(row)
    return row


# ─────────────────────────────── allowances ───────────────────────────────
def allowance_list(obj) -> List[dict]:
    """Allowance lines of a salary profile / revision. Profiles saved before allowance lines existed
    still carry the two fixed slots (add_1 / add_2): those count as taxable, not EPF-liable."""
    rows = getattr(obj, "allowances", None)
    if rows:
        return [{"name": r.get("name") or "Allowance", "amount": Decimal(str(r.get("amount") or 0)),
                 "epf_liable": bool(r.get("epf_liable")), "taxable": r.get("taxable", True) is not False} for r in rows]
    out = []
    for n in (1, 2):
        value = getattr(obj, f"add_{n}_value", None)
        if value:
            out.append({"name": getattr(obj, f"add_{n}_name", None) or f"Allowance {n}", "amount": Decimal(str(value)),
                        "epf_liable": False, "taxable": True})
    return out


def allowances_json(items) -> List[dict]:
    return [{"name": a.name, "amount": str(a.amount), "epf_liable": a.epf_liable, "taxable": a.taxable} for a in items or []]


# ─────────────────────────────── salary revisions ───────────────────────────────
def salary_for_period(db: Session, profile: EmployeeSalaryProfile, period_end: date):
    """The salary in force on the last day of the month: the latest revision that started by then,
    else the profile itself (employees set up before revisions existed)."""
    rev = (db.query(SalaryRevision)
           .filter(SalaryRevision.employee_id == profile.employee_id, SalaryRevision.effective_from <= period_end)
           .order_by(SalaryRevision.effective_from.desc()).first())
    return rev or profile


def salaries_for_period(db: Session, profiles: List[EmployeeSalaryProfile], period_end: date) -> dict:
    """salary_for_period for many employees in one query: {employee code: revision or profile}."""
    latest = {}
    for rev in (db.query(SalaryRevision)
                .filter(SalaryRevision.employee_id.in_([p.employee_id for p in profiles]), SalaryRevision.effective_from <= period_end)
                .order_by(SalaryRevision.employee_id, SalaryRevision.effective_from.desc())):
        latest.setdefault(rev.employee_id, rev)
    return {p.employee_id: latest.get(p.employee_id, p) for p in profiles}


def record_revision(db: Session, employee_id: str, effective_from: date, basic: Decimal, allowances: List[dict],
                    reason: str, remarks: Optional[str], user_id: int) -> SalaryRevision:
    """One revision per employee and start date: saving again on the same date corrects it."""
    row = db.query(SalaryRevision).filter(SalaryRevision.employee_id == employee_id,
                                          SalaryRevision.effective_from == effective_from).with_for_update().first()
    if row is None:
        row = SalaryRevision(employee_id=employee_id, effective_from=effective_from, created_by=user_id)
        db.add(row)
    row.basic_salary, row.allowances, row.reason, row.remarks, row.updated_by = basic, allowances, reason, remarks, user_id
    db.flush()
    return row


def revisions_of(db: Session, employee_id: str) -> List[dict]:
    rows = db.query(SalaryRevision).filter(SalaryRevision.employee_id == employee_id).order_by(SalaryRevision.effective_from.desc()).all()
    out, users = [], {}
    for i, r in enumerate(rows):
        lines = allowance_list(r)
        total = (r.basic_salary or ZERO) + sum((a["amount"] for a in lines), ZERO)
        prev = rows[i + 1] if i + 1 < len(rows) else None
        prev_total = ((prev.basic_salary or ZERO) + sum((a["amount"] for a in allowance_list(prev)), ZERO)) if prev else None
        if r.created_by and r.created_by not in users:
            u = db.query(User).filter(User.id == r.created_by).first()
            users[r.created_by] = f"{u.first_name or ''} {u.last_name or ''}".strip() if u else None
        out.append({"id": r.id, "employee_id": r.employee_id, "effective_from": r.effective_from, "basic_salary": r.basic_salary,
                    "allowances": [{**a, "amount": a["amount"]} for a in lines], "total": total,
                    "change": (total - prev_total) if prev_total is not None else None,
                    "change_percent": (round(float((total - prev_total) / prev_total * 100), 2) if prev_total else None),
                    "reason": r.reason, "remarks": r.remarks, "created_by_name": users.get(r.created_by)})
    return out


# ─────────────────────────────── attendance ───────────────────────────────
def attendance_minutes(db: Session, employee_ids: List[str], start: date, end: date, min_ot: int = 0) -> Dict[str, tuple]:
    """employee_id -> (overtime minutes, late minutes) inside the period.

    A day's overtime below ``min_ot`` minutes is not paid. Late minutes on a day with approved leave
    (a half day taken in the morning, say) are not cut: the leave already covers that time."""
    from sqlalchemy import and_, case, exists
    from app.modules.attendance.models import Leaves

    if not employee_ids or end < start:
        return {}
    on_leave = exists().where(and_(Leaves.employee_id == Attendance.employee_id, Leaves.status == "approved",
                                   Leaves.from_date <= Attendance.date, Leaves.to_date >= Attendance.date))
    ot = case((func.coalesce(Attendance.ot_mins, 0) >= max(min_ot, 1), Attendance.ot_mins), else_=0)
    late = case((on_leave, 0), else_=func.coalesce(Attendance.late_mins, 0))
    rows = (db.query(Attendance.employee_id, func.coalesce(func.sum(ot), 0), func.coalesce(func.sum(late), 0))
            .filter(Attendance.employee_id.in_(employee_ids), Attendance.date >= start, Attendance.date <= end)
            .group_by(Attendance.employee_id).all())
    return {e: (int(o or 0), int(l or 0)) for e, o, l in rows}


def month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def attendance_cutoff(batch: PayrollBatch) -> date:
    """Last attendance day the batch paid (old batches: the whole month)."""
    return batch.attendance_to or month_end(batch.payroll_year, batch.payroll_month)


def attendance_window(db: Session, year: int, month: int, today: date) -> tuple:
    """Attendance days a run for this month pays: from the day after last month's cut-off (so the days
    worked after an early run are not lost) up to today or the month end. When this month is run again after
    next month's run took its last days, those days stay with next month: nobody is paid twice for them."""
    start = date(year, month, 1)
    py, pm = (year, month - 1) if month > 1 else (year - 1, 12)
    prev = (db.query(PayrollBatch).filter(PayrollBatch.payroll_year == py, PayrollBatch.payroll_month == pm,
                                          PayrollBatch.status != "cancelled").first())
    if prev is not None and prev.attendance_to and prev.attendance_to < month_end(py, pm):
        start = date.fromordinal(prev.attendance_to.toordinal() + 1)
    end = min(month_end(year, month), today)
    ny, nm = (year, month + 1) if month < 12 else (year + 1, 1)
    later = (db.query(PayrollBatch).filter(PayrollBatch.payroll_year == ny, PayrollBatch.payroll_month == nm,
                                           PayrollBatch.status != "cancelled").first())
    if later is not None and later.attendance_from and later.attendance_from <= end:
        end = date.fromordinal(later.attendance_from.toordinal() - 1)
    return start, end


def working_days(db: Session, emps: List[Employee], start: date, end: date) -> Dict[str, set]:
    """employee code -> the dates between start and end that are working days on their shift and
    holiday list (a few queries per distinct shift / holiday list, not per employee)."""
    from app.modules.hr_core.models import HRShift
    from app.modules.hr_core.service import TimeService

    if end < start:
        return {e.employee_id: set() for e in emps}
    time_svc = TimeService(db)
    default = time_svc.default_shift()
    shifts = {s.id: s for s in db.query(HRShift).filter(HRShift.id.in_({e.shift_id for e in emps if e.shift_id}))} if emps else {}
    span = [date.fromordinal(o) for o in range(start.toordinal(), end.toordinal() + 1)]
    cache: Dict[tuple, set] = {}
    out = {}
    for e in emps:
        key = (e.shift_id, e.holiday_list_id)
        if key not in cache:
            shift = shifts.get(e.shift_id) or default
            offs = {int(x) for x in (shift.weekly_off_days if shift else "6").split(",") if x != ""}
            holidays = time_svc.holiday_dates(e.holiday_list_id, start, end)
            cache[key] = {d for d in span if d.weekday() not in offs and d not in holidays}
        out[e.employee_id] = cache[key]
    return out


def absent_days(db: Session, emps: List[Employee], start: date, end: date, working: Dict[str, set]) -> Dict[str, Decimal]:
    """Working days inside [start, end] with neither attendance nor approved leave, per employee code
    (only while the employee was employed)."""
    from app.modules.attendance.models import Leaves

    if not emps or end < start:
        return {}
    codes = [e.employee_id for e in emps]
    present: Dict[str, set] = {}
    for code, day in db.query(Attendance.employee_id, Attendance.date).filter(
            Attendance.employee_id.in_(codes), Attendance.date >= start, Attendance.date <= end):
        present.setdefault(code, set()).add(day)
    for code, a, b in db.query(Leaves.employee_id, Leaves.from_date, Leaves.to_date).filter(
            Leaves.employee_id.in_(codes), Leaves.status == "approved", Leaves.from_date <= end, Leaves.to_date >= start):
        for o in range(max(a, start).toordinal(), min(b, end).toordinal() + 1):
            present.setdefault(code, set()).add(date.fromordinal(o))
    out = {}
    for e in emps:
        first = max(start, e.date_of_joining) if e.date_of_joining else start
        last = min(end, e.last_working_date) if e.last_working_date else end
        days = {d for d in working.get(e.employee_id, set()) if first <= d <= last} - present.get(e.employee_id, set())
        if days:
            out[e.employee_id] = Decimal(len(days))
    return out


# ─────────────────────────────── statutory returns ───────────────────────────────
def _batch(db: Session, batch_id: int) -> PayrollBatch:
    batch = db.query(PayrollBatch).filter(PayrollBatch.id == batch_id).first()
    if not batch:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payroll batch not found")
    if batch.status == "cancelled":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This payroll batch was cancelled")
    return batch


def _name(emp: Employee) -> str:
    if emp.name_with_initials:
        return emp.name_with_initials
    u = emp.user
    return f"{u.first_name or ''} {u.last_name or ''}".strip() if u else emp.employee_id


def _epf_base(p: EmployeePayroll) -> Decimal:
    # Records made before epf_earnings existed contributed on basic salary
    if p.epf_earnings is not None:
        return Decimal(p.epf_earnings)
    return Decimal(p.basic_salary or 0)


STATUTORY_KINDS = ("epf", "etf", "apit", "bank")


def statutory_return(db: Session, batch_id: int, kind: str, branches: Optional[List[str]] = None) -> dict:
    """Rows + totals for one return of a payroll batch (only `branches`' employees when given)."""
    batch = _batch(db, batch_id)
    settings = payroll_settings(db)
    q = (db.query(EmployeePayroll, Employee)
         .join(Employee, Employee.employee_id == EmployeePayroll.employee_id)
         .options(joinedload(Employee.user))   # _name() falls back to the user: load it with the row
         .filter(EmployeePayroll.payroll_batch_no == batch.batch_no))
    if branches is not None:
        q = q.filter(or_(Employee.branch_code.in_(branches), Employee.branch_code.is_(None)))
    records = q.order_by(Employee.employee_id).all()
    period = date(batch.payroll_year, batch.payroll_month, 1).strftime("%B %Y")
    rows, warnings = [], []
    for p, e in records:
        base = {"employee_id": e.employee_id, "name": _name(e), "nic": e.nic or ""}
        if kind == "epf":
            ee, er = Decimal(p.less_epf_employee or 0), Decimal(p.epf_employer or 0)
            if not ee and not er:
                continue
            if not e.epf_no:
                warnings.append(f"{e.employee_id}: EPF member number missing")
            rows.append({**base, "member_no": e.epf_no or "", "earnings": _epf_base(p), "employee": ee, "employer": er, "total": ee + er})
        elif kind == "etf":
            amt = Decimal(p.etf_employer or 0)
            if not amt:
                continue
            if not (e.etf_no or e.epf_no):
                warnings.append(f"{e.employee_id}: ETF / EPF member number missing")
            rows.append({**base, "member_no": e.etf_no or e.epf_no or "", "earnings": _epf_base(p), "contribution": amt})
        elif kind == "apit":
            gross = Decimal(p.gross_salary or 0)
            taxable = Decimal(p.taxable_income) if p.taxable_income is not None else gross
            rows.append({**base, "tin": e.tin_no or "", "gross": gross, "taxable": taxable, "apit": Decimal(p.less_apit or 0)})
        elif kind == "bank":
            net = Decimal(p.net_salary or 0)
            if net <= 0:
                continue
            if not e.bank_account_no:
                warnings.append(f"{e.employee_id}: bank account missing - pay by cash or cheque")
            rows.append({**base, "bank": e.bank_name or "", "branch": e.bank_branch or "", "account_no": e.bank_account_no or "",
                         "account_name": e.bank_account_name or _name(e), "amount": net})
        else:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unknown return")
    money_keys = {"epf": ("earnings", "employee", "employer", "total"), "etf": ("earnings", "contribution"),
                  "apit": ("gross", "taxable", "apit"), "bank": ("amount",)}[kind]
    totals = {k: sum((r[k] for r in rows), ZERO) for k in money_keys}
    titles = {"epf": "EPF Form C - monthly contributions", "etf": "ETF Form R4 - monthly contributions",
              "apit": "APIT monthly schedule", "bank": "Salary bank transfer"}
    return {"kind": kind, "title": titles[kind], "batch_no": batch.batch_no, "period": period,
            "year": batch.payroll_year, "month": batch.payroll_month,
            "employer_epf_no": settings.employer_epf_no, "employer_tin": settings.employer_tin,
            "rows": rows, "totals": totals, "count": len(rows), "warnings": warnings}


def statutory_csv(data: dict) -> str:
    cols = {
        "epf": [("member_no", "Member No"), ("nic", "NIC"), ("name", "Name"), ("earnings", "Total Earnings"),
                ("employee", "Employee 8%"), ("employer", "Employer 12%"), ("total", "Total Contribution")],
        "etf": [("member_no", "Member No"), ("nic", "NIC"), ("name", "Name"), ("earnings", "Total Earnings"), ("contribution", "ETF 3%")],
        "apit": [("employee_id", "Emp No"), ("tin", "TIN"), ("nic", "NIC"), ("name", "Name"), ("gross", "Gross Pay"),
                 ("taxable", "Taxable Income"), ("apit", "APIT Deducted")],
        "bank": [("employee_id", "Emp No"), ("account_name", "Account Name"), ("bank", "Bank"), ("branch", "Branch"),
                 ("account_no", "Account No"), ("amount", "Amount")],
    }[data["kind"]]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([label for _k, label in cols])
    for r in data["rows"]:
        # Names / account names are free text: neutralise "=", "+", "-", "@" so a cell never runs as a formula.
        w.writerow([f"{r[k]:.2f}" if isinstance(r[k], Decimal) else csv_safe(r[k]) for k, _l in cols])
    w.writerow(["TOTAL"] + ["" for _ in cols[1:-1]] + [f"{data['totals'][cols[-1][0]]:.2f}"])
    return buf.getvalue()


# ─────────────────────────────── final settlement ───────────────────────────────
def _completed_years(start: date, end: date) -> int:
    years = end.year - start.year
    if (end.month, end.day) < (start.month, start.day):
        years -= 1
    return max(0, years)


def final_settlement(db: Session, emp: Employee) -> dict:
    """What is due when someone leaves: gratuity (Payment of Gratuity Act No. 12 of 1983 - half a month's
    salary for each completed year once 5 years are served), loans still owed and assets not returned.
    The last month's pro-rated salary is paid by the normal payroll run."""
    from .loans import loan_balance

    settings = payroll_settings(db)
    end = emp.last_working_date or tz.today()
    joined = emp.date_of_joining
    years = _completed_years(joined, end) if joined else 0
    profile = db.query(EmployeeSalaryProfile).filter(EmployeeSalaryProfile.employee_id == emp.employee_id).first()
    monthly = ZERO
    if profile:
        sal = salary_for_period(db, profile, end)
        monthly = Decimal(sal.basic_salary or 0) + sum((a["amount"] for a in allowance_list(sal) if a["epf_liable"]), ZERO)
    eligible = bool(settings.gratuity_enabled and joined and years >= 5)
    gratuity = q2(monthly / 2 * years) if eligible else ZERO

    loans = []
    for loan in db.query(HREmployeeLoan).filter(HREmployeeLoan.employee_pk == emp.id, HREmployeeLoan.status == "active").all():
        bal = loan_balance(db, loan)
        if bal > 0:
            loans.append({"loan_no": loan.loan_no, "loan_type": loan.loan_type, "balance": bal})
    owed = sum((l["balance"] for l in loans), ZERO)

    assets = []
    for a in db.query(EmployeesAssets).filter(EmployeesAssets.employee_id == emp.employee_id, EmployeesAssets.revoke_assignment.is_(False)).all():
        asset = a.asset
        assets.append({"id": a.id, "asset": f"{asset.inventory_no} - {asset.item}" if asset else f"Asset #{a.asset_id}"})

    last_month = None
    if emp.last_working_date:
        d = emp.last_working_date
        paid = db.query(EmployeePayroll.id).filter(
            EmployeePayroll.employee_id == emp.employee_id, EmployeePayroll.payroll_year == d.year,
            EmployeePayroll.payroll_month == d.month, func.coalesce(EmployeePayroll.status, "draft") != "cancelled").first()
        last_month = {"period": f"{d.year}-{d.month:02d}", "days": d.day, "days_in_month": calendar.monthrange(d.year, d.month)[1],
                      "processed": bool(paid)}

    notes = []
    if not joined:
        notes.append("Date of joining is not set, so service and gratuity cannot be worked out.")
    elif years < 5:
        notes.append(f"{years} completed year(s) of service: gratuity starts after 5 years.")
    if not settings.gratuity_enabled:
        notes.append("Gratuity is switched off in payroll settings (the Act applies to employers with 15 or more workers).")
    if loans:
        notes.append("Loans still owed are recovered in full by the last payroll run; anything left must be settled in cash.")
    if assets:
        notes.append("Company assets are still assigned to this employee.")

    return {"employee_pk": emp.id, "employee_id": emp.employee_id, "name": _name(emp), "status": emp.status,
            "date_of_joining": joined, "last_working_date": emp.last_working_date, "exit_type": emp.exit_type,
            "completed_years": years, "monthly_salary": monthly, "gratuity_eligible": eligible, "gratuity": gratuity,
            "loans": loans, "loans_owed": owed, "unreturned_assets": assets, "last_month": last_month,
            "net_settlement": gratuity - owed, "notes": notes}
