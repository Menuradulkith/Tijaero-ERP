"""HR fixes from the 2026-12-05 full check: attendance locks only up to the payroll cut-off, commissions
are paid by the run that carried them, holiday lists follow the year, absence / no-pay rate, negative net
pay, late cut on leave days, minimum overtime, lieu vs overtime, APIT and stamp duty cleared in the ledger."""
import calendar
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

HR = "/api/v1/hr"
TODAY = date.today()
FIRST = TODAY.replace(day=1)
LAST = TODAY.replace(day=calendar.monthrange(TODAY.year, TODAY.month)[1])
PERIOD = {"payroll_month": TODAY.month, "payroll_year": TODAY.year}


def _profile(c, e, basic=100000, **kw):
    r = c.post(f"{HR}/salary-profiles", json={"employee_id": e.employee_id, "basic_salary": basic, "allowances": [], **kw})
    assert r.status_code == 201, r.text
    return r.json()


def _run(c):
    r = c.post(f"{HR}/payroll/run", json=PERIOD)
    assert r.status_code == 201, r.text
    return r.json()


def _rec(batch, e):
    return next(x for x in batch["payroll_records"] if x["employee_id"] == e.employee_id)


def _settings(c, **changes):
    cur = c.get(f"{HR}/payroll-settings").json()
    r = c.put(f"{HR}/payroll-settings", json={**cur, **changes})
    assert r.status_code == 200, r.text


@pytest.fixture
def staff(db, make_branch, make_employee):
    br = make_branch()
    e = make_employee()
    e.branch_code = br.branch_code
    db.flush()
    return e, br


def _attend(db, e, br, day, **mins):
    from app.modules.attendance.models import Attendance
    row = Attendance(employee_id=e.employee_id, branch_code=br.branch_code, date=day, weekday=day.strftime("%A"),
                     work_mins=480, ot_mins=0, late_mins=0, early_mins=0, absent_mins=0, leave_mins=0, full_attended_mins=480)
    for k, v in mins.items():
        setattr(row, k, v)
    db.add(row)
    db.flush()
    return row


class TestAttendanceCutOff:
    def test_run_pays_up_to_today_and_later_days_stay_open(self, superclient, db, staff):
        from app.modules.hr.models import PayrollBatch
        from app.modules.hr.sl_payroll import attendance_window
        e, br = staff
        _profile(superclient, e)
        batch = _run(superclient)
        row = db.query(PayrollBatch).filter(PayrollBatch.id == batch["id"]).one()
        assert row.attendance_from == FIRST and row.attendance_to == TODAY
        if TODAY == FIRST:
            return
        # as if payroll had been run on the 1st: the 1st is locked, today is still open
        row.attendance_to = FIRST
        db.flush()
        body = {"employee_id": e.employee_id, "branch_code": br.branch_code, "check_in": "09:00", "check_out": "17:00"}
        locked = superclient.post(f"{HR}/attendance", json={**body, "date": FIRST.isoformat()})
        assert locked.status_code == 400 and "already paid attendance up to" in locked.json()["detail"]
        assert superclient.post(f"{HR}/attendance", json={**body, "date": TODAY.isoformat()}).status_code == 201
        # next month's run picks up from the day after the cut-off
        nxt = (LAST + timedelta(days=1))
        start, end = attendance_window(db, nxt.year, nxt.month, nxt + timedelta(days=10))
        assert start == FIRST + timedelta(days=1) and end == nxt + timedelta(days=10)


class TestHolidayListYear:
    def test_another_years_list_is_used_for_that_year(self, db):
        from app.modules.hr_core import models as m
        from app.modules.hr_core.service import TimeService
        old = m.HRHolidayList(name="Factory 2090", year=2090, is_default=False, active=True)
        twin = m.HRHolidayList(name="Factory 2091", year=2091, is_default=False, active=True)
        default = m.HRHolidayList(name="Everyone 2092", year=2092, is_default=True, active=True)
        db.add_all([old, twin, default])
        db.flush()
        db.add_all([m.HRHoliday(holiday_list_id=old.id, holiday_date=date(2090, 5, 1), name="May Day"),
                    m.HRHoliday(holiday_list_id=twin.id, holiday_date=date(2091, 5, 1), name="May Day"),
                    m.HRHoliday(holiday_list_id=default.id, holiday_date=date(2092, 5, 1), name="May Day")])
        db.flush()
        svc = TimeService(db)
        assert svc.holiday_dates(old.id, date(2090, 1, 1), date(2090, 12, 31)) == {date(2090, 5, 1)}
        assert svc.holiday_dates(old.id, date(2091, 1, 1), date(2091, 12, 31)) == {date(2091, 5, 1)}      # same name, next year
        assert svc.holiday_dates(old.id, date(2092, 1, 1), date(2092, 12, 31)) == {date(2092, 5, 1)}      # that year's default
        assert svc.holiday_dates(old.id, date(2090, 12, 1), date(2091, 6, 1)) == {date(2091, 5, 1)}       # a range over the new year


class TestNoPay:
    def test_a_whole_month_of_no_pay_is_a_whole_month_unpaid(self, superclient, db, staff):
        from app.modules.attendance.models import Leaves
        e, _ = staff
        db.add(Leaves(employee_id=e.employee_id, leave_type="unpaid", from_date=FIRST, to_date=LAST, leave_reason="r",
                      leave_duration=20, leave_time="FULL DAY", status="approved"))
        db.flush()
        _profile(superclient, e, 60000)
        rec = _rec(_run(superclient), e)
        assert D(rec["less_nopay"]) == D("60000.00") and D(rec["net_salary"]) == 0

    def test_absence_is_cut_only_when_the_setting_is_on(self, superclient, db, staff):
        from app.modules.hr.sl_payroll import working_days
        e, br = staff
        _profile(superclient, e, 60000)
        month = working_days(db, [e], FIRST, LAST)[e.employee_id]
        so_far = sorted(d for d in month if d <= TODAY)
        if len(so_far) < 2:
            pytest.skip("needs two working days so far this month")
        _attend(db, e, br, so_far[0])                       # present one day, absent the rest
        off = _run(superclient)
        assert D(_rec(off, e)["nopay_days"]) == 0
        assert superclient.post(f"{HR}/payroll/batches/{off['id']}/cancel").status_code == 200
        _settings(superclient, deduct_absence=True)
        rec = _rec(_run(superclient), e)
        assert D(rec["nopay_days"]) == len(so_far) - 1
        assert D(rec["less_nopay"]) == (D(60000) / len(month) * (len(so_far) - 1)).quantize(D("0.01"))

    def test_deductions_above_the_pay_stop_the_run(self, superclient, staff):
        e, _ = staff
        _profile(superclient, e, 30000)
        assert superclient.post(f"{HR}/deductions", json={"employee_id": e.id, "reason": "too much", "amount": 50000}).status_code == 201
        code = e.employee_id   # the run rolls back, which also drops this test's unsaved employee
        r = superclient.post(f"{HR}/payroll/run", json=PERIOD)
        assert r.status_code == 400 and code in r.json()["detail"] and "more than the pay" in r.json()["detail"]

    def test_headline_amount_beyond_its_components_is_deducted(self, db, superclient, staff):
        from app.modules.hr.models import SalaryDeductions
        e, _ = staff
        _profile(superclient, e, 100000)
        db.add(SalaryDeductions(employee_id=e.id, reason="mixed", amount=D(5000), late_deductions=D(1000)))
        db.flush()
        rec = _rec(_run(superclient), e)
        assert D(rec["less_late_deductions"]) == 1000 and D(rec["less_other_deductions"]) == 4000


class TestOvertimeAndLate:
    def test_short_overtime_is_not_paid_and_late_on_a_leave_day_is_not_cut(self, superclient, db, staff):
        from app.modules.attendance.models import Leaves
        from app.modules.hr.sl_payroll import working_days
        e, br = staff
        days = sorted(d for d in working_days(db, [e], FIRST, LAST)[e.employee_id] if d <= TODAY)
        if len(days) < 2:
            pytest.skip("needs two working days so far this month")
        _attend(db, e, br, days[0], ot_mins=20, late_mins=240)      # morning half-day leave: "late" by 4 hours
        _attend(db, e, br, days[1], ot_mins=90, late_mins=30)
        db.add(Leaves(employee_id=e.employee_id, leave_type="casual", from_date=days[0], to_date=days[0], leave_reason="r",
                      leave_duration=0.5, leave_time="MORNING", status="approved"))
        db.flush()
        _profile(superclient, e, 120000)
        _settings(superclient, ot_min_minutes=30, deduct_late=True, pay_overtime=True)
        rec = _rec(_run(superclient), e)
        assert D(rec["ot_hours"]) == D("1.50")                                        # the 20 minutes are dropped
        assert D(rec["less_late_deductions"]) == (D(120000) / 240 * D("0.5")).quantize(D("0.01"))   # only the 30 minutes

    def test_lieu_day_replaces_the_overtime_of_that_day(self, db, superclient, staff):
        from app.modules.hr_core.service import TimeService
        e, br = staff
        d = TODAY
        while TimeService(db).is_non_working(e, d) is None:
            d -= timedelta(days=1)
        row = _attend(db, e, br, d, ot_mins=480)
        r = superclient.post(f"{HR}/leave-allocations/lieu", json={"employee_pk": e.id, "worked_date": d.isoformat()})
        assert r.status_code in (200, 201), r.text
        db.refresh(row)
        assert row.ot_mins == 0


class TestLedgerAndGuards:
    def test_statutory_payment_clears_apit_and_stamp_duty(self, db, superclient, staff, make_user):
        from app.modules.finance.accounting_models import ChartOfAccounts, GeneralLedger
        from app.modules.finance.purchase_expense_payroll_gl import PurchaseExpensePayrollGL
        from app.modules.hr.models import PayrollBatch
        e, _ = staff
        _profile(superclient, e, 400000)                     # high enough for APIT
        batch = _run(superclient)
        rec = _rec(batch, e)
        assert D(rec["less_apit"]) > 0 and D(rec["less_stamp_duty"]) > 0
        row = db.query(PayrollBatch).filter(PayrollBatch.id == batch["id"]).one()
        row.statutory_payment_date = TODAY
        je = PurchaseExpensePayrollGL(db).post_statutory_payment_to_gl(row, user_id=make_user()[0].id)
        assert je is not None
        lines = dict(db.query(ChartOfAccounts.account_code, GeneralLedger.debit_amount)
                     .join(ChartOfAccounts, ChartOfAccounts.id == GeneralLedger.account_id)
                     .filter(GeneralLedger.journal_entry_id == je.id, GeneralLedger.debit_amount > 0).all())
        assert D(str(lines["2150"])) == D(rec["less_apit"]) and D(str(lines["2140"])) == D(rec["less_stamp_duty"])

    def test_a_profile_used_by_payroll_cannot_be_deleted(self, superclient, staff):
        e, _ = staff
        p = _profile(superclient, e)
        _run(superclient)
        assert superclient.delete(f"{HR}/salary-profiles/{p['id']}").status_code == 400

    def test_carry_forward_without_last_years_allocation_row(self, db, staff, make_user):
        from app.modules.hr_core import schemas as s
        from app.modules.hr_core.service import LeavePolicyService
        e, _ = staff
        e.date_of_joining = date(TODAY.year - 3, 1, 1)
        db.flush()
        user = make_user(is_superuser=True)[0]
        LeavePolicyService(db).generate(s.GenerateAllocationsIn(year=TODAY.year + 1, employee_pk=e.id, carry_forward=True), user.id)
        from app.modules.hr_core import models as m
        annual = (db.query(m.HRLeaveAllocation).join(m.HRLeaveType, m.HRLeaveType.id == m.HRLeaveAllocation.leave_type_id)
                  .filter(m.HRLeaveAllocation.employee_pk == e.id, m.HRLeaveAllocation.year == TODAY.year + 1,
                          m.HRLeaveType.code == "annual").one())
        assert annual.carried_forward == 7        # 14 unused, capped at the type's carry-forward maximum
