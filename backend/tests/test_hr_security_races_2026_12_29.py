"""HR races, duplicates and access rules found on 2026-12-29 (each was reproduced against a live server first).

The harness shares one connection, so real concurrency was proven live; here the rules, the database
guards and the payroll lock are pinned."""
import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.auth.models import User
from app.core import timezone as tz
from app.db.session import engine
from app.modules.attendance.models import Attendance, Leaves
from app.modules.common.models import Approvals
from app.modules.employees.models import EmployeePayroll, EmployeesAssets
from app.modules.hr import locks
from app.modules.hr.models import PayrollBatch
from app.modules.hr.sales_commission_models import MonthlyBranchSalesSummary, SalesOfficerMonthlyCommission

API = "/api/v1"
HR = f"{API}/hr"
EMP = f"{API}/employees"
TODAY = tz.today()
PERIOD = TODAY.strftime("%Y-%m")
HR_PERMS = [("hr_dashboard", "view")] + [(r, a) for r in ("salary_profiles", "deductions", "payroll", "promotions", "leave_allocations", "attendance", "employees")
                                         for a in ("view", "create", "update", "delete")]


def _uid():
    return uuid.uuid4().hex[:8]


def _person(client, branch, salary=None, **extra):
    r = client.post(f"{EMP}/", json={"first_name": "A", "last_name": _uid(), "branch_code": branch.branch_code, "date_of_joining": "2024-01-01", **extra})
    assert r.status_code == 201, r.text
    e = r.json()
    if salary:
        r = client.post(f"{HR}/salary-profiles", json={"employee_id": e["employee_id"], "basic_salary": salary, "effective_from_date": "2024-01-01"})
        assert r.status_code == 201, r.text
    return e


@pytest.fixture
def no_batches(db):
    """The dev database may hold live batches of these months."""
    db.query(EmployeePayroll).filter(EmployeePayroll.payroll_year >= TODAY.year - 1).update({"status": "cancelled"})
    db.query(PayrollBatch).filter(PayrollBatch.payroll_year >= TODAY.year - 1).update({"status": "cancelled"})
    db.commit()


@pytest.fixture
def officer(superclient, api, superuser, make_user, make_branch):
    """An HR officer with every HR permission, who is also an employee. Returns (own record, switch to them, switch back)."""
    branch = make_branch()
    user, token = make_user(permissions=HR_PERMS, branches=[branch])
    r = superclient.post(f"{EMP}/", json={"user_id": user.id, "employee_id": f"HR{_uid()}", "branch_code": branch.branch_code, "date_of_joining": "2024-01-01"})
    assert r.status_code == 201, r.text
    return {"me": r.json(), "branch": branch, "as_me": lambda: api(token), "as_admin": lambda: api(superuser[1])}


def _leave_day(client, e, start=40):
    d = TODAY + timedelta(days=start)
    while True:
        n = client.get(f"{HR}/leave-days", params={"employee_id": e["employee_id"], "leave_type": "casual", "from_date": str(d), "to_date": str(d)}).json()["days"]
        if n == 1:
            return d
        d += timedelta(days=1)


def _leave(client, e):
    d = _leave_day(client, e)
    r = client.post(f"{HR}/leaves", json={"employee_id": e["employee_id"], "leave_type": "casual", "from_date": str(d), "to_date": str(d), "leave_reason": "x", "leave_duration": 1})
    assert r.status_code == 201, r.text
    return r.json()


class TestOwnRecord:
    def test_nobody_changes_their_own_pay_leave_or_hours(self, officer):
        me, branch = officer["me"], officer["branch"]
        admin = officer["as_admin"]()
        r = admin.post(f"{HR}/salary-profiles", json={"employee_id": me["employee_id"], "basic_salary": 100000, "effective_from_date": "2024-01-01"})
        profile = r.json()["id"]
        annual = next(t["id"] for t in admin.get(f"{HR}/leave-types").json() if t["code"] == "annual")
        c = officer["as_me"]()
        code, pk, day = me["employee_id"], me["id"], str(TODAY - timedelta(days=1))
        attempts = {
            "salary": c.put(f"{HR}/salary-profiles/{profile}", json={"employee_id": code, "basic_salary": 900000}),
            "loan": c.post(f"{HR}/loans", json={"employee_pk": pk, "issue_date": str(TODAY), "amount": 1000, "start_period": PERIOD}),
            "payroll": c.post(f"{HR}/payroll", json={"employee_id": code, "payroll_month": TODAY.month, "payroll_year": TODAY.year, "basic_salary": 1}),
            "deduction": c.post(f"{HR}/deductions", json={"employee_id": pk, "reason": "x", "amount": 1}),
            "promotion": c.post(f"{HR}/promotions", json={"employee_id": code, "designation": "CEO", "appointed_date": str(TODAY)}),
            "leave days": c.post(f"{HR}/leave-allocations", json={"employee_pk": pk, "leave_type_id": annual, "year": TODAY.year, "allocated": 300}),
            "hours": c.post(f"{HR}/attendance", json={"employee_id": code, "branch_code": branch.branch_code, "date": day, "check_in": "05:00", "check_out": "23:00"}),
            "clock in for another day": c.post(f"{HR}/attendance/check-in", json={"employee_id": code, "branch_code": branch.branch_code, "date": day, "check_in": "05:00"}),
            "joining date": c.put(f"{EMP}/{pk}", json={"date_of_joining": "2010-01-01"}),
        }
        assert {k: r.status_code for k, r in attempts.items()} == {k: 403 for k in attempts}

    def test_own_contact_details_and_clock_in_still_work(self, officer, no_batches):
        me, c = officer["me"], officer["as_me"]()
        assert c.put(f"{EMP}/{me['id']}", json={"city": "Galle"}).status_code == 200
        r = c.post(f"{HR}/attendance/check-in", json={"employee_id": me["employee_id"], "branch_code": officer["branch"].branch_code})
        assert r.status_code == 200, r.text

    def test_the_same_officer_may_do_it_for_a_colleague(self, officer):
        other = _person(officer["as_admin"](), officer["branch"])
        r = officer["as_me"]().post(f"{HR}/salary-profiles", json={"employee_id": other["employee_id"], "basic_salary": 50000})
        assert r.status_code == 201, r.text


class TestAccess:
    def test_separation_cannot_switch_off_a_stronger_login(self, db, officer, make_user):
        boss, _ = make_user(permissions=[("users", "update"), ("groups", "update")], branches=[officer["branch"]])
        rec = officer["as_admin"]().post(f"{EMP}/", json={"user_id": boss.id, "employee_id": f"B{_uid()}", "branch_code": officer["branch"].branch_code, "date_of_joining": "2024-01-01"}).json()
        body = {"exit_type": "termination", "last_working_date": str(TODAY)}
        c = officer["as_me"]()
        assert c.post(f"{EMP}/{rec['id']}/separate", json={**body, "deactivate_user": True}).status_code == 403
        db.expire_all()
        assert db.get(User, boss.id).is_active is True
        assert c.post(f"{EMP}/{rec['id']}/separate", json=body).status_code == 200   # the separation itself is HR's job

    def test_only_visible_accounts_can_be_linked(self, api, make_user, make_branch):
        mine, other = make_branch(), make_branch()
        foreign, _ = make_user(branches=[other])
        _, tok = make_user(permissions=[("employees", "create"), ("employees", "view")], branches=[mine])
        r = api(tok).post(f"{EMP}/", json={"user_id": foreign.id, "employee_id": f"E{_uid()}", "branch_code": mine.branch_code, "date_of_birth": "1980-01-01"})
        assert r.status_code == 404

    def test_leave_days_of_another_branch(self, superclient, api, make_user, make_branch):
        e = _person(superclient, make_branch())
        _, tok = make_user(permissions=[("leaves", "view")], branches=[make_branch()])
        r = api(tok).get(f"{HR}/leave-days", params={"employee_id": e["employee_id"], "leave_type": "casual", "from_date": str(TODAY), "to_date": str(TODAY)})
        assert r.status_code == 403

    def test_reference_list_shows_own_branch_employees(self, superclient, api, make_user, make_branch):
        mine, other = make_branch(), make_branch()
        a, b = _person(superclient, mine), _person(superclient, other)
        _, tok = make_user(permissions=[("employees", "view")], branches=[mine])
        ids = {e["id"] for e in api(tok).get(f"{API}/common/reference-data", params={"include": "employees"}).json()["employees"]}
        assert a["id"] in ids and b["id"] not in ids

    def test_an_asset_of_another_branch_cannot_be_handed_out(self, db, superclient, api, make_user, make_branch):
        from app.modules.inventory.models import CompanyAssets
        mine, other = make_branch(), make_branch()
        e = _person(superclient, mine)
        asset = CompanyAssets(inventory_no=f"AS-{_uid()}", item="Laptop", branch_code=other.branch_code, status="available")
        db.add(asset)
        db.commit()
        _, tok = make_user(permissions=[("hr_dashboard", "view"), ("hr_assets", "create")], branches=[mine])
        assert api(tok).post(f"{HR}/employee-assets", json={"employee_id": e["employee_id"], "asset_id": asset.id}).status_code == 403

    def test_bank_list_needs_payroll_processing(self, superclient, api, superuser, make_user, make_branch, no_batches):
        branch = make_branch()
        _person(superclient, branch, salary=100000)
        batch = superclient.post(f"{HR}/payroll/run", json={"payroll_month": TODAY.month, "payroll_year": TODAY.year}).json()
        url = f"{HR}/payroll/batches/{batch['id']}/returns/bank"
        for perm, expected in ((("payroll", "view"), 403), (("payroll_processing", "view"), 200)):
            _, tok = make_user(permissions=[("hr_dashboard", "view"), perm], branches=[branch])
            assert api(tok).get(url).status_code == expected
            assert api(tok).get(url + "/csv").status_code == expected

    def test_a_payroll_is_not_approved_by_someone_who_added_to_it(self, superclient, api, superuser, make_user, make_branch, no_batches):
        branch = make_branch()
        _person(superclient, branch, salary=100000)
        extra = _person(superclient, branch)
        batch = superclient.post(f"{HR}/payroll/run", json={"payroll_month": TODAY.month, "payroll_year": TODAY.year}).json()
        _, tok = make_user(permissions=[("hr_dashboard", "view"), ("payroll", "create"), ("payroll_approvals", "approve")], branches=[branch])
        r = api(tok).post(f"{HR}/payroll", json={"employee_id": extra["employee_id"], "payroll_month": TODAY.month, "payroll_year": TODAY.year, "basic_salary": 5})
        assert r.status_code == 201, r.text
        assert api(superuser[1]).post(f"{HR}/payroll/batches/{batch['id']}/submit").status_code == 200
        assert api(tok).post(f"{HR}/payroll/batches/{batch['id']}/approve", json={}).status_code == 403


class TestApprovalsScreen:
    def test_leave_is_really_approved_and_rejected(self, db, superclient, make_branch):
        e = _person(superclient, make_branch())
        lv = _leave(superclient, e)
        assert superclient.post(f"{API}/common/approvals/{lv['approval_id']}/approve", json={}).status_code == 200
        assert superclient.get(f"{HR}/leaves/{lv['id']}").json()["status"] == "approved"
        lv = _leave(superclient, _person(superclient, make_branch()))
        assert superclient.post(f"{API}/common/approvals/{lv['approval_id']}/reject", json={"remarks": "busy"}).status_code == 200
        got = superclient.get(f"{HR}/leaves/{lv['id']}").json()
        assert (got["status"], got["rejection_reason"]) == ("rejected", "busy")

    def test_own_leave_and_other_branches_stay_refused(self, superclient, api, make_user, make_branch):
        mine = make_branch()
        user, tok = make_user(permissions=[("common", "view"), ("leave_approvals", "approve")], branches=[mine])
        own = superclient.post(f"{EMP}/", json={"user_id": user.id, "employee_id": f"L{_uid()}", "branch_code": mine.branch_code, "date_of_joining": "2024-01-01"}).json()
        own_leave = _leave(superclient, own)
        foreign = _leave(superclient, _person(superclient, make_branch()))
        c = api(tok)
        assert c.post(f"{API}/common/approvals/{own_leave['approval_id']}/approve", json={}).status_code == 400
        assert c.post(f"{API}/common/approvals/{foreign['approval_id']}/approve", json={}).status_code == 403
        assert c.get(f"{API}/common/approvals/{foreign['approval_id']}").status_code == 404

    def test_claim(self, superclient, make_branch):
        branch = make_branch()
        r = superclient.post(f"{HR}/reimbursements", json=_claim(branch, _person(superclient, branch))).json()
        assert superclient.post(f"{API}/common/approvals/{r['approval_id']}/approve", json={}).status_code == 200
        assert superclient.get(f"{HR}/reimbursements/{r['id']}").json()["status"] == "approved"

    def test_leaving_closes_the_open_leave_request(self, db, superclient, make_branch):
        e = _person(superclient, make_branch())
        lv = _leave(superclient, e)
        assert superclient.post(f"{EMP}/{e['id']}/separate", json={"exit_type": "termination", "last_working_date": str(TODAY)}).status_code == 200
        db.expire_all()
        assert db.get(Leaves, lv["id"]).status == "cancelled"
        assert db.get(Approvals, lv["approval_id"]).status == "cancelled"


def _claim(branch, e, **item):
    return {"employee_id": e["employee_id"], "branch_code": branch.branch_code, "claim_date": str(TODAY), "reimbursement_type": "travel",
            "items": [{"expense_type": "transport", "amount": 1500, **item}]}


class TestDuplicates:
    def test_receipt_is_paid_once(self, superclient, make_branch):
        branch = make_branch()
        a, b = _person(superclient, branch), _person(superclient, branch)
        no, url = f"R{_uid()}", f"{HR}/reimbursements"
        first = superclient.post(url, json=_claim(branch, a, receipt_number=no, receipt_date=str(TODAY)))
        assert first.status_code == 201
        again = superclient.post(url, json=_claim(branch, a, receipt_number=no.lower()))
        assert again.status_code == 400 and first.json()["reimbursement_no"] in again.text
        assert superclient.post(url, json=_claim(branch, b, receipt_number=no, receipt_date=str(TODAY))).status_code == 400   # a colleague
        assert superclient.post(url, json=_claim(branch, b, receipt_number=no, receipt_date=str(TODAY - timedelta(days=3)))).status_code == 201   # another shop
        assert superclient.post(url, json=_claim(branch, a, receipt_number=no + "X")).status_code == 201   # another receipt, same amount
        superclient.post(f"{url}/{first.json()['id']}/reject", json={"rejection_reason": "wrong bill"})
        assert superclient.post(url, json=_claim(branch, a, receipt_number=no, receipt_date=str(TODAY))).status_code == 201   # rejected = free again

    def test_double_submit(self, superclient, make_branch):
        branch = make_branch()
        e = _person(superclient, branch)
        assert [superclient.post(f"{HR}/reimbursements", json=_claim(branch, e)).status_code for _ in range(2)] == [201, 400]
        line = {"employee_id": e["id"], "reason": "Broken phone", "amount": 500}
        assert [superclient.post(f"{HR}/deductions", json=line).status_code for _ in range(2)] == [201, 400]
        assert superclient.post(f"{HR}/deductions", json={**line, "amount": 600}).status_code == 201

    def test_promotion_edited_into_a_copy(self, superclient, make_branch):
        e = _person(superclient, make_branch())
        body = lambda d: {"employee_id": e["employee_id"], "designation": d, "appointed_date": str(TODAY)}  # noqa: E731
        superclient.post(f"{HR}/promotions", json=body("Lead"))
        second = superclient.post(f"{HR}/promotions", json=body("Manager")).json()
        assert superclient.put(f"{HR}/promotions/{second['id']}", json=body("lead")).status_code == 400
        assert superclient.put(f"{HR}/promotions/{second['id']}", json=body("Manager")).status_code == 200

    def test_lieu_day_survives_an_edit_of_the_remarks(self, db, superclient, make_branch, no_batches):
        branch = make_branch()
        e = _person(superclient, branch)
        off = next(d for d in (TODAY - timedelta(days=i) for i in range(1, 15)) if superclient.get(
            f"{HR}/leave-days", params={"employee_id": e["employee_id"], "leave_type": "casual", "from_date": str(d), "to_date": str(d)}).json()["days"] == 0)
        superclient.post(f"{HR}/attendance", json={"employee_id": e["employee_id"], "branch_code": branch.branch_code, "date": str(off), "check_in": "09:00", "check_out": "15:00"})
        grant = lambda: superclient.post(f"{HR}/leave-allocations/lieu", json={"employee_pk": e["id"], "worked_date": str(off), "days": 1})  # noqa: E731
        assert grant().status_code == 200
        row = superclient.get(f"{HR}/leave-allocations", params={"year": off.year, "employee_pk": e["id"]}).json()["items"][0]
        r = superclient.put(f"{HR}/leave-allocations/{row['id']}", json={"allocated": 0, "adjustment": 1, "remarks": "checked"})
        assert r.status_code == 200 and "checked" in r.json()["remarks"] and f"[lieu {off}]" in r.json()["remarks"]
        assert grant().status_code == 400

    def test_commission_inside_a_payroll_is_not_marked_paid_by_hand(self, db, superclient, make_branch, no_batches):
        branch = make_branch()
        e = _person(superclient, branch, salary=100000)
        summary = MonthlyBranchSalesSummary(branch_code=branch.branch_code, fiscal_year=2025, fiscal_month=1, month_name="January 2025", period_start_date=date(2025, 1, 1),
                                            period_end_date=date(2025, 1, 31), status="commission_calculated")
        old = EmployeePayroll(employee_id=e["employee_id"], basic_salary=1, payroll_month=2, payroll_year=2025, status="completed", payment_status="paid")
        db.add_all([summary, old])
        db.flush()
        com = SalesOfficerMonthlyCommission(monthly_sales_summary_id=summary.id, employee_id=e["id"], branch_code=branch.branch_code, fiscal_year=2025, fiscal_month=1,
                                            branch_gross_profit=1, commission_percentage=1, total_commission_pool=1, total_branch_employees=1,
                                            individual_commission_amount=7000, status="approved")
        db.add(com)
        db.commit()
        assert superclient.post(f"{HR}/payroll/run", json={"payroll_month": TODAY.month, "payroll_year": TODAY.year}).status_code == 201
        r = superclient.post(f"{HR}/sales-commissions/commissions/{com.id}/mark-paid", params={"payroll_id": old.id})
        assert r.status_code == 400 and "already in payroll" in r.text

    def test_rerun_leaves_next_months_attendance_days_alone(self, db, no_batches):
        from app.modules.hr.sl_payroll import attendance_window
        first = TODAY.replace(day=1)
        prev_end = first - timedelta(days=1)
        db.add(PayrollBatch(batch_no=f"T-{_uid()}", payroll_month=TODAY.month, payroll_year=TODAY.year, status="draft",
                            attendance_from=prev_end - timedelta(days=5), attendance_to=TODAY))
        db.commit()
        assert attendance_window(db, prev_end.year, prev_end.month, TODAY)[1] == prev_end - timedelta(days=6)

    def test_commission_figures_follow_the_branches(self, db, superclient, api, make_user, make_branch):
        mine, other = make_branch(), make_branch()
        for b in (mine, other):
            e = _person(superclient, b)
            s = MonthlyBranchSalesSummary(branch_code=b.branch_code, fiscal_year=2025, fiscal_month=1, month_name="x", period_start_date=date(2025, 1, 1),
                                          period_end_date=date(2025, 1, 31), status="commission_calculated")
            db.add(s)
            db.flush()
            db.add(SalesOfficerMonthlyCommission(monthly_sales_summary_id=s.id, employee_id=e["id"], branch_code=b.branch_code, fiscal_year=2025, fiscal_month=1,
                                                 branch_gross_profit=1, commission_percentage=1, total_commission_pool=1, total_branch_employees=1,
                                                 individual_commission_amount=100, status="approved"))
        db.commit()
        _, tok = make_user(permissions=[("hr_dashboard", "view"), ("hr_sales_commissions", "view")], branches=[mine])
        c = api(tok)
        rows = c.get(f"{HR}/sales-commissions/payroll-ready", params={"fiscal_year": 2025, "fiscal_month": 1}).json()
        assert {r["branch_code"] for r in rows} == {mine.branch_code}
        assert c.get(f"{HR}/sales-commissions/dashboard/stats").json()["total_commissions_approved"] == 1


class TestGuards:
    @pytest.mark.parametrize("kind", ["attendance", "batch", "payroll", "asset"])
    def test_database_refuses_the_second_row(self, db, superclient, make_branch, no_batches, kind):
        from app.modules.inventory.models import CompanyAssets
        branch = make_branch()
        e = _person(superclient, branch)
        asset = CompanyAssets(inventory_no=f"AS-{_uid()}", item="Laptop", branch_code=branch.branch_code, status="available")
        db.add(asset)
        db.flush()
        code = e["employee_id"]
        row = {
            "attendance": lambda: Attendance(employee_id=code, branch_code=branch.branch_code, date=TODAY),
            "batch": lambda: PayrollBatch(batch_no=f"T-{_uid()}", payroll_month=TODAY.month, payroll_year=TODAY.year, status="draft"),
            "payroll": lambda: EmployeePayroll(employee_id=code, basic_salary=1, payroll_month=TODAY.month, payroll_year=TODAY.year, status="draft"),
            "asset": lambda: EmployeesAssets(employee_id=code, asset_id=asset.id, revoke_assignment=False),
        }[kind]
        db.add(row())
        db.flush()
        db.add(row())
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

    def test_data_entry_waits_for_a_payroll_run_then_says_so(self, superclient, make_branch, monkeypatch):
        e = _person(superclient, make_branch())
        monkeypatch.setattr(locks, "_WAIT", "200ms")
        with engine.connect() as run:   # another session in the middle of a run
            run.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": locks._KEY})
            r = superclient.post(f"{HR}/deductions", json={"employee_id": e["id"], "reason": "x", "amount": 1})
            run.rollback()
        assert r.status_code == 409 and "Payroll is being processed" in r.text

    def test_attendance_changes_are_logged(self, db, superclient, make_branch, no_batches):
        from app.common.audit import AuditLog
        branch = make_branch()
        e = _person(superclient, branch)
        row = superclient.post(f"{HR}/attendance", json={"employee_id": e["employee_id"], "branch_code": branch.branch_code, "date": str(TODAY - timedelta(days=1)),
                                                         "check_in": "09:00", "check_out": "17:00"}).json()
        assert superclient.put(f"{HR}/attendance/{row['id']}", json={"check_out": "20:00"}).status_code == 200
        assert superclient.delete(f"{HR}/attendance/{row['id']}").status_code == 204
        logs = db.query(AuditLog).filter(AuditLog.entity_type == "attendance", AuditLog.entity_id == row["id"]).order_by(AuditLog.id).all()
        assert [x.action for x in logs] == ["create", "update", "delete"]
        assert logs[1].changes["check_out"] == ["17:00:00", "20:00:00"]
