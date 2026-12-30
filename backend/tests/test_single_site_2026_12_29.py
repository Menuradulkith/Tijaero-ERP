"""The ERP has no branches: one company site ("MAIN") is filled in behind the scenes."""
from __future__ import annotations

import csv
import io
import uuid

import pytest

from app.auth.rbac import Permissions
from app.common.site import MAIN_SITE, doc_prefix


def test_document_numbers_carry_no_branch():
    assert doc_prefix("INV", MAIN_SITE) == "INV"
    assert doc_prefix("INV", None) == "INV"


def test_quotation_number_has_no_branch(db):
    from app.modules.sales.quotation_models import QuoteType
    from app.modules.sales.quotation_repository import SalesQuoteRepository

    number = SalesQuoteRepository().get_next_quote_number(db, QuoteType.QUOTATION.value, MAIN_SITE)
    assert number.startswith("QT-") and MAIN_SITE not in number and number.count("-") == 1


def test_branch_api_and_permissions_are_gone(superclient):
    assert superclient.get("/api/v1/branches").status_code == 404
    assert not any(p.startswith("BRANCH") for p in vars(Permissions))


def test_user_created_without_branch_gets_the_main_site(db, superclient):
    from app.auth.models import Group

    role = Group(name=f"Site {uuid.uuid4().hex[:8]}")
    db.add(role)
    db.flush()
    from app.auth.models import User

    name = f"site_{uuid.uuid4().hex[:8]}"
    r = superclient.post("/api/v1/users", json={
        "username": name, "email": f"{name}@example.com", "first_name": "No",
        "last_name": "Branch", "employee_id": name, "group_ids": [role.id], "password": "Str0ng!Pass9"})
    assert r.status_code in (200, 201), r.text
    user = db.query(User).filter(User.username == name).one()
    assert [b.branch_code for b in user.branches] == [MAIN_SITE]


def test_many_locations_with_unique_names(superclient):
    first, second = f"Rack {uuid.uuid4().hex[:6]}", f"Rack {uuid.uuid4().hex[:6]}"
    for name in (first, second):
        r = superclient.post("/api/v1/common/locations", json={"name": name})
        assert r.status_code in (200, 201), r.text
    r = superclient.post("/api/v1/common/locations", json={"name": first.upper()})
    assert r.status_code in (400, 409), r.text


@pytest.mark.parametrize("path", [
    "/api/v1/sales/export-csv", "/api/v1/finance/expenses/export-csv", "/api/v1/finance/bank-deposits/export-csv",
    "/api/v1/purchasing/export-csv"])
def test_exports_have_no_branch_column(superclient, path):
    r = superclient.get(path)
    assert r.status_code == 200, r.text
    header = next(csv.reader(io.StringIO(r.text.lstrip("\ufeff"))))
    assert not any("branch" in h.lower() for h in header)


def test_reports_offer_no_branch(superclient):
    r = superclient.get("/api/v1/reporting/center/catalog")
    assert r.status_code == 200, r.text
    assert "branch" not in r.text.lower()
