"""Employees without a login, generated employee numbers, "what is missing" filters and the HR home overview."""
import uuid

import pytest

from app.auth.models import User
from app.core import timezone as tz
from app.modules.hr.models import PayrollBatch

EMP = "/api/v1/employees"
HR = "/api/v1/hr"


def _uid():
    return uuid.uuid4().hex[:8]


def _person(client, branch, **extra):
    r = client.post(f"{EMP}/", json={"first_name": "Kamal", "last_name": "Perera", "branch_code": branch.branch_code, **extra})
    assert r.status_code == 201, r.text
    return r.json()


class TestEmployeeWithoutLogin:
    def test_name_and_branch_are_enough_and_nobody_can_sign_in(self, db, superclient, make_branch):
        branch = make_branch()
        e = _person(superclient, branch)
        assert e["full_name"] == "Kamal Perera" and e["has_login"] is False
        assert e["employee_id"].startswith("EMP-")
        user = db.query(User).filter(User.id == e["user_id"]).one()
        assert (user.is_active, user.is_staff, user.is_superuser, user.groups) == (False, False, False, [])
        assert [b.id for b in user.branches] == [branch.id]

    def test_generated_numbers_go_up(self, superclient, make_branch):
        branch = make_branch()
        first, second = (int(_person(superclient, branch)["employee_id"].split("-")[1]) for _ in range(2))
        assert second == first + 1

    def test_linked_login_still_works(self, superclient, make_user):
        user, _ = make_user()
        r = superclient.post(f"{EMP}/", json={"user_id": user.id, "employee_id": f"E{_uid()}"})
        assert r.status_code == 201 and r.json()["has_login"] is True

    @pytest.mark.parametrize("drop", ["first_name", "last_name", "branch_code"])
    def test_required_fields(self, superclient, make_branch, drop):
        body = {"first_name": "A", "last_name": "B", "branch_code": make_branch().branch_code}
        body.pop(drop)
        assert superclient.post(f"{EMP}/", json=body).status_code == 422

    def test_a_login_and_a_name_together_are_refused(self, superclient, make_user):
        user, _ = make_user()
        assert superclient.post(f"{EMP}/", json={"user_id": user.id, "first_name": "Other", "last_name": "Name"}).status_code == 422

    def test_employee_id_is_unique_whatever_the_case(self, superclient, make_branch):
        branch, code = make_branch(), f"QX-{_uid()}"
        _person(superclient, branch, employee_id=code)
        r = superclient.post(f"{EMP}/", json={"first_name": "A", "last_name": "B", "branch_code": branch.branch_code, "employee_id": code.upper()})
        assert r.status_code == 400

    def test_other_branch_is_refused(self, make_user, make_branch, api):
        mine, other = make_branch(), make_branch()
        _, token = make_user(permissions=[("employees", "create"), ("employees", "view")], branches=[mine])
        r = api(token).post(f"{EMP}/", json={"first_name": "A", "last_name": "B", "branch_code": other.branch_code})
        assert r.status_code == 403

    def test_rename(self, superclient, make_branch):
        e = _person(superclient, make_branch())
        r = superclient.put(f"{EMP}/{e['id']}", json={"last_name": "Silva"})
        assert r.status_code == 200 and r.json()["full_name"] == "Kamal Silva"
        assert superclient.put(f"{EMP}/{e['id']}", json={"last_name": " "}).status_code == 422

    def test_hr_cannot_rename_an_administrator(self, superclient, superuser, make_user, api):
        admin, _ = superuser
        r = superclient.post(f"{EMP}/", json={"user_id": admin.id, "employee_id": f"E{_uid()}"})
        assert r.status_code == 201, r.text
        _, token = make_user(permissions=[("employees", "update"), ("employees", "view")])
        assert api(token).put(f"{EMP}/{r.json()['id']}", json={"first_name": "Mallory"}).status_code == 403


class TestMissingAndOverview:
    def _ids(self, client, branch, missing):
        r = client.get(f"{EMP}/paged", params={"missing": missing, "branch_code": branch.branch_code})
        assert r.status_code == 200, r.text
        return {i["id"] for i in r.json()["items"]}

    def test_missing_filters(self, superclient, make_branch):
        branch = make_branch()
        dept = superclient.post(f"{HR}/departments", json={"code": f"D{_uid()}", "name": f"Dept {_uid()}"}).json()
        bare = _person(superclient, branch)
        full = _person(superclient, branch, department_id=dept["id"], bank_account_no="12345678")
        r = superclient.post(f"{HR}/salary-profiles", json={"employee_id": full["employee_id"], "basic_salary": 50000})
        assert r.status_code == 201, r.text
        for what in ("department", "salary", "bank"):
            assert self._ids(superclient, branch, what) == {bare["id"]}, what
        assert self._ids(superclient, branch, "designation") == {bare["id"], full["id"]}

    def test_overview_counts_follow_the_users_branches(self, superclient, make_user, make_branch, api):
        branch = make_branch()
        _person(superclient, branch)
        _, token = make_user(permissions=[("hr_dashboard", "view")], branches=[branch])
        _, other = make_user(permissions=[("hr_dashboard", "view")], branches=[make_branch()])
        mine = api(token).get(f"{HR}/overview").json()
        theirs = api(other).get(f"{HR}/overview").json()
        # employees without a branch are visible to everyone, so compare instead of expecting 1
        assert mine["today"]["employees"] == theirs["today"]["employees"] + 1
        assert mine["missing"]["salary"] == theirs["missing"]["salary"] + 1
        t = mine["today"]
        assert t["present"] + t["on_leave"] + t["not_marked"] == t["employees"]

    def test_overview_payroll_ignores_cancelled_batches(self, db, superclient):
        today = tz.today()
        db.query(PayrollBatch).filter(PayrollBatch.payroll_year == today.year, PayrollBatch.payroll_month == today.month).update({"status": "cancelled"})
        db.commit()
        assert superclient.get(f"{HR}/overview").json()["payroll"]["current"] is None
        db.add(PayrollBatch(batch_no=f"QA-{_uid()}", payroll_month=today.month, payroll_year=today.year, status="draft"))
        db.commit()
        assert superclient.get(f"{HR}/overview").json()["payroll"]["current"]["status"] == "draft"

    def test_overview_needs_permission(self, client, make_user, api):
        assert client.get(f"{HR}/overview").status_code == 401
        _, token = make_user()
        assert api(token).get(f"{HR}/overview").status_code == 403
