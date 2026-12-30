"""One rule for every document that needs approval: saving keeps a draft, Submit sends it for approval once, and
correcting a rejected one sends it again by itself."""
from datetime import date
from types import SimpleNamespace

import pytest

from tests.test_hr_core import HR, _new_employee, _weekday
from tests.test_product_bom_structure_2026_11_21 import _detail, _mat, _save, _step, _url, default_center  # noqa: F401
from tests.test_product_design_brief_2026_11_20 import make_item  # noqa: F401
from tests.test_purchase_order_rules import _body as _po_body
from tests.test_purchase_return_rules_2026_10_22 import _body as _return_body
from tests.test_qa_audit_fixes_2026_11_03_sales import S, _order, shop  # noqa: F401

pytestmark = pytest.mark.draft_flow
AP = "/api/v1/common/approvals"
PO = "/api/v1/purchasing/orders"
RET = "/api/v1/purchasing/returns"
W = "/api/v1/warehouse/transfer-notes"
EXP = "/api/v1/finance/expenses"
KINDS = ["order", "return", "transfer", "leave", "claim", "credit_sale", "bom"]


@pytest.fixture
def make(request, db, superclient, make_branch, make_supplier, make_product, make_sales_stock, make_location, make_user):
    """make(kind) -> a saved document: its url, how to submit it, its status, and an edit (None: never edited)."""
    c = superclient

    def saved(r, base, status="status", waiting="pending", edit=None):
        assert r.status_code in (200, 201), r.text
        url = f"{base}/{r.json()['id']}"
        return SimpleNamespace(url=url, get=lambda: c.get(url).json(), submit=lambda: c.post(f"{url}/submit"),
                               status=status, waiting=waiting, edit=edit and (lambda: edit(url)))

    def order():
        return saved(c.post(PO, json=_po_body(make_branch(), make_supplier(), make_product())), PO, waiting="pending_approval",
                     edit=lambda url: c.patch(url, json={"remarks": "changed"}))

    def return_():
        branch = make_branch()
        return saved(c.post(RET, json=_return_body(make_sales_stock(product=make_product(), branch=branch), branch)), RET)

    def transfer():
        a, b = make_branch(), make_branch()
        src, dst, product = make_location(branch=a), make_location(branch=b), make_product()
        unit = make_sales_stock(product=product, branch=a, location=src)
        body = {"created_date": date.today().isoformat(), "from_location_id": src.id, "to_location_id": dst.id,
                "branch_code": a.branch_code, "items": [{"product_id": product.id, "barcode": unit.barcode, "quantity": 1,
                                                          "branch_code": a.branch_code}]}
        return saved(c.post(W, json=body), W, edit=lambda url: c.put(url, json={**body, "items": [], "remark": "changed"}))

    def leave():
        day = _weekday(10).isoformat()
        body = {"employee_id": _new_employee(c, make_user)[1]["employee_id"], "leave_type": "unpaid", "from_date": day, "to_date": day,
                "leave_reason": "r", "leave_duration": 1}
        return saved(c.post(f"{HR}/leaves", json=body), f"{HR}/leaves", edit=lambda url: c.put(url, json={"leave_reason": "changed"}))

    def claim():
        body = {"employee_id": _new_employee(c, make_user)[1]["employee_id"], "claim_date": date.today().isoformat(),
                "items": [{"expense_type": "transport", "amount": 100}]}
        return saved(c.post(f"{HR}/reimbursements", json=body), f"{HR}/reimbursements",
                     edit=lambda url: c.patch(url, json={"items": [{"expense_type": "transport", "amount": 60}]}))

    def credit_sale():
        body = _order(request.getfixturevalue("shop"), payment_method="credit", cash_amount=0, override_credit_validation=True)
        return saved(c.post(f"{S}/", json=body), S, status="approval_status", waiting="pending_approval")

    def bom():
        product, item = make_product(), request.getfixturevalue("make_item")("FABRIC")
        _detail(db, product, item)
        url = _url(product)

        def save(name="Cutting"):
            version = (c.get(url).json() or {}).get("version")
            r = _save(c, product, [_step(name, _mat(item))], version=version)
            assert r.status_code == 200, r.text
            return r

        save()
        return SimpleNamespace(url=url, get=lambda: c.get(url).json(), status="status", waiting="pending", edit=lambda: save("Sewing"),
                               submit=lambda: c.post(f"{url}/submit", json={"expected_version": c.get(url).json()["version"]}))

    makers = {"order": order, "return": return_, "transfer": transfer, "leave": leave, "claim": claim, "credit_sale": credit_sale, "bom": bom}
    return lambda kind: makers[kind]()


def _decide(c, doc, action, **body):
    r = c.post(f"{AP}/{doc.get()['approval_id']}/{action}", json=body)
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("kind", KINDS)
def test_saved_as_a_draft_and_submitted_once(superclient, make, kind):
    doc = make(kind)
    got = doc.get()
    assert got[doc.status] == "draft" and got["approval_id"] is None
    r = doc.submit()
    assert r.status_code == 200, r.text
    got = doc.get()
    assert got[doc.status] == doc.waiting and got["approval_id"]
    assert doc.submit().status_code in (400, 409)
    _decide(superclient, doc, "approve")
    assert doc.get()[doc.status] not in ("draft", doc.waiting, "rejected")
    assert doc.submit().status_code in (400, 409)


@pytest.mark.parametrize("kind", [k for k in KINDS if k not in ("return", "credit_sale")])
def test_editing_a_draft_keeps_it_and_correcting_a_rejected_one_sends_it_again(superclient, make, kind):
    doc = make(kind)
    assert doc.edit().status_code == 200
    assert doc.get()[doc.status] == "draft" and doc.get()["approval_id"] is None
    assert doc.submit().status_code == 200
    first = doc.get()["approval_id"]
    _decide(superclient, doc, "reject", remarks="Fix it")
    assert doc.get()[doc.status] == "rejected"
    r = doc.edit()
    assert r.status_code == 200, r.text
    got = doc.get()
    assert got[doc.status] == doc.waiting and got["approval_id"] and got["approval_id"] != first
    _decide(superclient, doc, "approve")


def test_changing_the_lines_of_a_claim_changes_its_total(make):
    doc = make("claim")
    assert float(doc.edit().json()["total_amount"]) == 60 and len(doc.get()["items"]) == 1


def test_a_claim_cannot_take_a_receipt_used_on_another(superclient, make):
    line = {"items": [{"expense_type": "transport", "amount": 10, "receipt_number": "QA-R-1"}]}
    assert superclient.patch(make("claim").url, json=line).status_code == 200
    r = superclient.patch(make("claim").url, json=line)
    assert r.status_code == 400 and "already claimed" in r.json()["detail"], r.text


def test_a_draft_credit_order_can_be_changed_but_not_approved(superclient, make):
    doc = make("credit_sale")
    assert superclient.post(f"{doc.url}/approve").status_code in (400, 403)
    assert doc.get()["approval_status"] == "draft"


def test_who_may_submit(superclient, api, make_user, superuser, make):
    doc = make("claim")
    viewer = make_user(permissions=[("hr_dashboard", "view"), ("reimbursements", "view")])[1]
    assert api(viewer).post(f"{doc.url}/submit").status_code == 403
    api(superuser[1])  # the client's headers are shared
    assert doc.get()["status"] == "draft"


def test_correcting_a_rejected_expense_sends_it_again(superclient, make_branch):
    e = superclient.post(EXP, json={"expense_category": "utilities", "expense_amount": "500.00", "branch_code": make_branch().branch_code,
                                    "vendor_name": "CEB", "description": "bill"}).json()
    url = f"{EXP}/{e['id']}"
    assert superclient.put(url, json={"description": "b"}).json()["status"] == "pending"  # a draft stays a draft
    assert superclient.post(f"{url}/submit").status_code == 200
    assert superclient.post(f"{url}/reject", json={"rejection_reason": "Wrong amount"}).status_code == 200
    r = superclient.put(url, json={"expense_amount": "450.00"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "submitted" and r.json()["rejection_reason"] is None
