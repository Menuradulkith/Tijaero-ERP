"""Customers: a new customer is a draft, submitted for approval once every tab is filled in, active when approved;
the toggle only moves active <-> inactive."""
import uuid
from datetime import timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from app.common.audit import AuditLog
from app.core import timezone as tz
from app.modules.customers.models import Customer
from tests.test_qa_audit_fixes_2026_11_03_sales import Q, S, _sent_quote, _order, shop  # noqa: F401

C = "/api/v1/customers"
AP = "/api/v1/common/approvals"
PAYMENT = {"bank_account_name": "QA", "bank_name": "QA Bank", "bank_account_no": "123456"}


def _general(**kw):
    u = uuid.uuid4().hex[:8]
    return {"customer_name": f"QA Draft {u}", "title": "Mr", "gender": "m", "civil_status": "single", "no_of_kids": "0",
            "mobile_contact_number": "+94771234567", "customer_category": "customer", "tax_area": "domestic_standard",
            "accounting_group": "local_trade", "vat_registration_number": "VAT-QA-1", **kw}


@pytest.fixture
def address(db):
    from app.modules.common.models import Country

    return {"addresses": [{"address_type": "billing", "address_line1": "1 Main St", "city": "Colombo",
                           "country_id": db.query(Country.id).first()[0]}]}


@pytest.fixture
def new(superclient):
    def make(**kw):
        r = superclient.post(f"{C}/", json=_general(**kw))
        assert r.status_code == 201, r.text
        return r.json()
    return make


@pytest.fixture
def put(superclient):
    return lambda c, **body: superclient.put(f"{C}/{c['id']}", json=body)


@pytest.fixture
def approved(superclient, new, address):
    """A complete customer, submitted and approved."""
    def make(**kw):
        c = new(**{**address, **PAYMENT, **kw})
        return _decide(superclient, _submit(superclient, c))
    return make


def _state(c):
    return c["is_draft"], c["active"], c["missing_tabs"]


def _submit(client, c):
    r = client.post(f"{C}/{c['id']}/submit", json={})
    assert r.status_code == 200, r.text
    return r.json()


def _decide(client, c, action="approve", **body):
    r = client.post(f"{AP}/{c['approval_id']}/{action}", json=body)
    assert r.status_code == 200, r.text
    return client.get(f"{C}/{c['id']}").json()


def _actions(db, c):
    rows = db.query(AuditLog.action).filter(AuditLog.entity_type == "customer", AuditLog.entity_id == c["id"]).order_by(AuditLog.id)
    return [a for (a,) in rows]


def test_filling_in_the_tabs_does_not_activate_it(new, put, address):
    c = new(active=True)
    assert _state(c) == (True, False, ["Address", "Payment"])
    assert _state(put(c, **address).json()) == (True, False, ["Payment"])
    assert _state(put(c, **PAYMENT).json()) == (True, False, [])


def test_a_customer_sent_complete_is_still_a_draft(new, address):
    assert _state(new(**address, **PAYMENT)) == (True, False, [])


def test_submit_and_approve_make_it_active(superclient, db, new, address):
    c = _submit(superclient, new(**address, **PAYMENT))
    assert c["pending_approval"] and c["is_draft"] and not c["active"] and c["submitted_by_name"]
    c = _decide(superclient, c)
    assert _state(c) == (False, True, []) and not c["pending_approval"]
    assert _actions(db, c) == ["create", "submit", "approve"]


def test_an_incomplete_customer_cannot_be_submitted(superclient, new):
    r = superclient.post(f"{C}/{new()['id']}/submit", json={})
    assert r.status_code == 400 and "Address and Payment tabs" in r.json()["detail"]


def test_it_is_locked_while_waiting_and_submitted_once(superclient, new, put, address):
    c = _submit(superclient, new(**address, **PAYMENT))
    for body in ({"occupation": "x"}, {"bank_account_no": "999"}, {"active": True}):
        r = put(c, **body)
        assert r.status_code == 400 and "waiting for approval" in r.json()["detail"], r.text
    assert superclient.post(f"{C}/{c['id']}/submit", json={}).status_code == 400
    _decide(superclient, c)
    assert superclient.post(f"{C}/{c['id']}/submit", json={}).status_code == 400  # already approved
    assert superclient.post(f"{AP}/{c['approval_id']}/approve", json={}).status_code == 400  # already decided


def test_contact_persons_are_locked_while_waiting(superclient, new, address):
    c = _submit(superclient, new(**address, **PAYMENT))
    billing = {**address["addresses"][0], "contact": {"title": "Mr", "full_name": "P", "phone": "+94771234500"}}
    r = superclient.put(f"{C}/{c['id']}", json={"addresses": [billing]})
    assert r.status_code == 400 and "waiting for approval" in r.json()["detail"], r.text


def test_rejecting_needs_a_reason_and_returns_it_to_draft(superclient, db, new, put, address):
    c = _submit(superclient, new(**address, **PAYMENT))
    assert superclient.post(f"{AP}/{c['approval_id']}/reject", json={}).status_code == 400
    c = _decide(superclient, c, "reject", remarks="Wrong bank account")
    assert _state(c) == (True, False, []) and c["rejection_reason"] == "Wrong bank account" and not c["pending_approval"]
    c = put(c, bank_account_no="777").json()  # correcting it sends it again, without Submit
    assert c["pending_approval"] and c["rejection_reason"] is None
    assert _decide(superclient, c)["active"] is True


def test_who_may_submit_and_approve(superclient, api, make_user, superuser, new, address):
    ids = [new(**address, **PAYMENT)["id"] for _ in range(2)]
    base = [("customers", "view"), ("customers", "update")]
    viewer, both, plain = (make_user(permissions=p)[1] for p in (
        [("customers", "view")], [*base, ("customer_approvals", "approve")], base))
    assert api(viewer).post(f"{C}/{ids[0]}/submit", json={}).status_code == 403
    mine = _submit(api(both), {"id": ids[0]})
    r = api(both).post(f"{AP}/{mine['approval_id']}/approve", json={})
    assert r.status_code == 403 and "you submitted" in r.json()["detail"], r.text
    r = api(plain).post(f"{AP}/{mine['approval_id']}/approve", json={})
    assert r.status_code == 403 and "customer_approvals" in r.json()["detail"], r.text
    other = _submit(api(plain), {"id": ids[1]})
    assert _decide(api(both), other)["active"] is True
    api(superuser[1])  # the client's headers are shared


def test_a_made_up_approval_row_does_not_activate_it(superclient, new, address):
    c = new(**address, **PAYMENT)
    r = superclient.post(AP, json={"approval_for": f"customer:{c['id']}:{c['customer_no']}"})
    assert r.status_code == 201, r.text
    assert superclient.post(f"{AP}/{r.json()['id']}/approve", json={}).status_code == 400
    assert superclient.get(f"{C}/{c['id']}").json()["is_draft"] is True


def test_every_added_address_must_be_complete_and_billing_is_needed(new, put, address):
    billing = address["addresses"][0]
    shipping = {**billing, "address_type": "shipping"}
    c = new(**PAYMENT, addresses=[billing, {**shipping, "city": ""}])
    assert _state(c) == (True, False, ["Address"])
    assert _state(put(c, addresses=[billing, shipping]).json()) == (True, False, [])
    assert _state(put(c, addresses=[shipping]).json()) == (True, False, ["Address"])


def test_a_draft_cannot_be_activated_by_hand(new, put, address):
    c = new()
    r = put(c, active=True)
    assert r.status_code == 400 and "Address and Payment tabs" in r.json()["detail"]
    r = put(new(**address, **PAYMENT), active=True)
    assert r.status_code == 400 and "Submit it for approval" in r.json()["detail"]
    assert _state(put(c, active=False, occupation="x").json())[0] is True


def test_toggle_moves_between_active_and_inactive(approved, put):
    c = approved()
    assert _state(put(c, active=False).json()) == (False, False, [])
    assert put(c, active=True).json()["active"] is True


def test_editing_an_approved_customer_sends_it_for_approval_again(superclient, db, approved, put):
    c = approved()
    edited = put(c, occupation="x").json()
    assert edited["pending_approval"] and not edited["active"] and edited["approval_id"] != c["approval_id"]
    c = _decide(superclient, edited)
    assert _state(c) == (False, True, []) and c["occupation"] == "x"
    assert _actions(db, c)[-3:] == ["update", "submit", "approve"]


def test_saving_without_a_change_does_not_send_it(approved, put):
    c = approved()
    assert put(c, customer_name=c["customer_name"], occupation=c["occupation"]).json()["active"] is True


def test_an_inactive_customer_stays_inactive_after_the_new_approval(superclient, approved, put):
    c = approved()
    put(c, active=False)
    c = _decide(superclient, put(c, occupation="x").json())
    assert _state(c) == (False, False, [])


def test_rejecting_an_edit_keeps_it_blocked_until_it_is_corrected(superclient, approved, put):
    c = _decide(superclient, put(approved(), occupation="x").json(), "reject", remarks="No")
    assert not c["active"] and not c["pending_approval"]
    assert _decide(superclient, put(c, occupation="y").json())["active"] is True


def test_active_needs_complete_tabs_except_for_older_customers(db, new, approved, put):
    c = approved()
    assert put(c, bank_name="").status_code == 400
    old = db.get(Customer, new()["id"])
    old.is_draft, old.active = False, True  # saved before drafts existed
    db.flush()
    old_ref = {"id": old.id}
    assert put(old_ref, active=False).status_code == 200
    r = put(old_ref, active=True)
    assert r.status_code == 400 and "Address and Payment tabs" in r.json()["detail"]


def test_drafts_have_their_own_filter_and_stay_out_of_active_lists(superclient, new, approved, put, address):
    tag = uuid.uuid4().hex[:8]
    draft = new(customer_name=f"{tag} d")
    waiting = _submit(superclient, new(customer_name=f"{tag} p", **address, **PAYMENT))
    on = approved(customer_name=f"{tag} a")
    off = approved(customer_name=f"{tag} i")
    put(off, active=False)

    def ids(**params):
        return [x["id"] for x in superclient.get(f"{C}/paged", params={"q": tag, **params}).json()["items"]]

    assert ids(draft=True) == [draft["id"]]
    assert ids(pending=True) == [waiting["id"]]
    assert ids(active=True) == [on["id"]]
    assert ids(active=False) == [off["id"]]
    assert ids(sort_by="active") == [off["id"], draft["id"], waiting["id"], on["id"]]
    listed = {x["id"] for x in superclient.get(f"{C}/", params={"active_only": True, "limit": 100000}).json()}
    assert on["id"] in listed and draft["id"] not in listed
    rows = superclient.get(f"{C}/export-csv").text.splitlines()
    assert next(x for x in rows if f"{tag} d" in x).endswith(",Draft")
    assert next(x for x in rows if f"{tag} p" in x).endswith(",Pending Approval")


def test_a_draft_cannot_be_used_and_the_message_says_why(superclient, db, new):
    from app.auth.models import Branch
    from app.modules.customers.credit_service import customer_credit_service

    c = new()
    branch = db.query(Branch).filter(Branch.active.is_(True)).first()
    r = superclient.post("/api/v1/finance/advance-payments", json={
        "customer_id": c["id"], "branch_code": branch.branch_code, "payment_method": "cash", "payment_amount": 100,
        "cheque_date": "2026-12-29"})
    assert r.status_code == 400 and "still a draft" in r.json()["detail"], r.text
    check = customer_credit_service.validate_customer_for_credit_sale(db, c["id"])
    assert any("draft" in e for e in check["errors"])


def test_the_database_refuses_an_active_draft(db):
    row = Customer(customer_no=uuid.uuid4().hex[:8], customer_name="X", credit_days=0, max_credit_limit=0, active=True, is_draft=True,
                   date_joined=tz.now(), customer_type="individual")
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.add(row)
            db.flush()


@pytest.fixture
def draft_quote(superclient, db, shop, new):  # noqa: F811
    """A quotation sent to a draft customer."""
    customer = new()
    q = _sent_quote(superclient, (shop[0], db.get(Customer, customer["id"]), *shop[2:]))
    return customer, q, superclient.get(f"{Q}/{q['id']}").json()["items"][0]["id"]


def test_a_draft_can_have_a_quotation_but_no_order(superclient, draft_quote):
    _customer, q, item_id = draft_quote
    q_url = f"{Q}/{q['id']}"
    partial = {"items": [{"item_id": item_id, "quantity": 1}]}
    for path, body in (("convert", {"payment_method": "cash", "cash_amount": 100}), ("partial-so", partial)):
        r = superclient.post(f"{q_url}/{path}", json=body)
        assert r.status_code == 400 and "still a draft" in r.json()["detail"], (path, r.text)


def test_the_order_goes_through_once_the_customer_is_approved(superclient, draft_quote, put, address):
    customer, q, item_id = draft_quote
    put(customer, **address, **PAYMENT)
    waiting = _submit(superclient, customer)
    r = superclient.post(f"{Q}/{q['id']}/partial-so", json={"items": [{"item_id": item_id, "quantity": 1}]})
    assert r.status_code == 400 and "waiting for approval" in r.json()["detail"], r.text
    _decide(superclient, waiting)
    r = superclient.post(f"{Q}/{q['id']}/partial-so", json={"items": [{"item_id": item_id, "quantity": 1}]})
    assert r.status_code in (200, 201), r.text


def test_a_direct_order_for_a_draft_is_refused(superclient, db, shop, new):  # noqa: F811
    draft = db.get(Customer, new()["id"])
    r = superclient.post(S + "/", json=_order((shop[0], draft, *shop[2:])))
    assert r.status_code == 400 and "still a draft" in r.json()["detail"], r.text


def test_an_inactive_customer_gets_neither(superclient, db, shop):  # noqa: F811
    q = _sent_quote(superclient, shop)
    item_id = superclient.get(f"{Q}/{q['id']}").json()["items"][0]["id"]
    shop[1].active = False
    db.flush()
    r = superclient.post(f"{Q}/{q['id']}/partial-so", json={"items": [{"item_id": item_id, "quantity": 1}]})
    assert r.status_code == 400 and "is inactive" in r.json()["detail"], r.text
    r = superclient.post(f"{Q}/", json={"branch_code": shop[0].branch_code, "customer_id": shop[1].id, "valid_until": (tz.today() + timedelta(days=14)).isoformat(),
                                        "items": [{"product_id": shop[2].id, "quantity": 1, "selling_price": 100,
                                                   "minimum_selling_price": 10, "warrenty_month": "12"}]})
    assert r.status_code == 400 and "is inactive" in r.json()["detail"], r.text


def test_the_quotation_picker_lists_drafts_with_their_status(superclient, new):
    c = new()
    rows = superclient.get("/api/v1/common/reference-data", params={"include": "customers"}).json()["customers"]
    row = next(x for x in rows if x["id"] == c["id"])
    assert row["is_draft"] is True and row["active"] is False


def test_an_open_quotation_can_be_moved_to_a_draft_customer(superclient, shop, new):  # noqa: F811
    r = superclient.post(f"{Q}/", json={"branch_code": shop[0].branch_code, "customer_id": shop[1].id,
                                        "valid_until": (tz.today() + timedelta(days=14)).isoformat(),
                                        "items": [{"product_id": shop[2].id, "quantity": 1, "selling_price": 100,
                                                   "minimum_selling_price": 10, "warrenty_month": "12"}]})
    assert r.status_code == 201, r.text
    r = superclient.put(f"{Q}/{r.json()['id']}", json={"customer_id": new()["id"]})
    assert r.status_code == 200, r.text
