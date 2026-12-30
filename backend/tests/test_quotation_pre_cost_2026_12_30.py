"""Quotation lines keep the pre-cost they were priced on; only users with cost_price:view can read it."""
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from app.common.site import MAIN_SITE
from app.auth.models import Branch, Permission, User
from app.modules.sales.quotation_models import SalesQuoteItem
from tests.test_product_bom_structure_2026_11_21 import (  # noqa: F401
    _approved, _detail, _mat, _save, _step, default_center,
)
from tests.test_product_design_brief_2026_11_20 import make_item  # noqa: F401

Q = "/api/v1/sales/quotes"
VIEW, COST = ("quotations", "view"), ("cost_price", "view")


def _body(customer, *products, **kw):
    return {"customer_id": customer.id, "valid_until": (date.today() + timedelta(days=14)).isoformat(), **kw,
            "items": [{"product_id": p.id, "quantity": 2, "selling_price": 1250, "minimum_selling_price": 0,
                       "warrenty_month": "12"} for p in products]}


def _create(c, customer, *products):
    r = c.post(f"{Q}/", json=_body(customer, *products))
    assert r.status_code == 201, r.text
    return r.json()


def _costs(c, quote_id):
    r = c.get(f"{Q}/{quote_id}/costs")
    assert r.status_code == 200, r.text
    return {x["product_id"]: x["unit_cost"] for x in r.json()}


def _pre(c, *products):
    r = c.get(f"{Q}/pre-costs", params={"product_ids": [p.id for p in products]})
    assert r.status_code == 200, r.text
    return {x["product_id"]: x["unit_cost"] for x in r.json()}


def test_line_keeps_the_cost_it_was_priced_on(db, superclient, make_customer, make_product):
    customer, a, b, free = make_customer(), make_product(cost_price=1000), make_product(cost_price=300), make_product(cost_price=0)
    assert _pre(superclient, a, b, free) == {a.id: 1000, b.id: 300, free.id: None}
    q = _create(superclient, customer, a, free)
    assert _costs(superclient, q["id"]) == {a.id: 1000, free.id: None}

    a.cost_price, free.cost_price = 1500, 70
    db.commit()
    assert _costs(superclient, q["id"]) == {a.id: 1000, free.id: None}  # a later cost does not touch it
    assert _pre(superclient, a) == {a.id: 1500}

    # editing: the same product keeps its cost, a new one and one that had none get today's
    r = superclient.put(f"{Q}/{q['id']}", json={"items": _body(customer, a, b, free)["items"]})
    assert r.status_code == 200, r.text
    assert _costs(superclient, q["id"]) == {a.id: 1000, b.id: 300, free.id: 70}


def test_cost_from_the_client_is_ignored_and_never_in_the_quotation(db, superclient, make_customer, make_product):
    p, body = make_product(cost_price=1000), None
    body = _body(make_customer(), p)
    body["items"][0]["unit_cost"] = 1
    created = superclient.post(f"{Q}/", json=body)
    assert created.status_code == 201, created.text
    qid = created.json()["id"]
    assert db.query(SalesQuoteItem).filter_by(quote_id=qid).one().unit_cost == D(1000)
    for r in (created, superclient.get(f"{Q}/{qid}"), superclient.get(f"{Q}/")):
        assert r.status_code == 200 or r is created
        assert "unit_cost" not in r.text


@pytest.mark.parametrize("perms, status", [([VIEW], 403), ([COST], 403), ([VIEW, COST], 200)])
def test_needs_cost_permission(api, superclient, make_user, db, make_customer, make_product, perms, status):
    p = make_product(cost_price=1000)
    main = db.query(Branch).filter_by(branch_code=MAIN_SITE).one()
    q = _create(superclient, make_customer(), p)
    c = api(make_user(permissions=perms, branches=[main])[1])
    assert c.get(f"{Q}/{q['id']}/costs").status_code == status
    assert c.get(f"{Q}/pre-costs", params={"product_ids": [p.id]}).status_code == status


def test_bad_requests(superclient):
    assert superclient.get(f"{Q}/99999999/costs").status_code == 404
    assert superclient.get(f"{Q}/pre-costs").status_code == 422
    assert superclient.get(f"{Q}/pre-costs", params={"product_ids": [2 ** 40]}).status_code == 422
    assert superclient.get(f"{Q}/pre-costs", params={"product_ids": [99999999]}).json() == []


def test_bom_cost_uses_the_preferred_supplier_price(
    db, superclient, make_product, make_item, make_supplier,  # noqa: F811
):
    """The product's own cost is not what it is priced on once it has an approved BOM."""
    from app.modules.materials.models import MaterialSupplier

    p, cloth, tag = make_product(cost_price=33), make_item(), make_item()  # items cost 10 each
    _detail(db, p, cloth, tag)
    assert _save(superclient, p, [_step("Root", _mat(cloth, 2), _mat(tag))]).status_code == 200
    assert _pre(superclient, p) == {p.id: 33}
    _approved(superclient, p)
    db.refresh(p)
    assert p.cost_price == 30 and _pre(superclient, p) == {p.id: 30}

    db.query(MaterialSupplier).filter_by(material_id=cloth.id).update({"is_preferred": False})
    db.add(MaterialSupplier(material_id=cloth.id, supplier_id=make_supplier().id, cost_price=25, is_preferred=True, active=True))
    db.commit()
    assert _pre(superclient, p) == {p.id: 60}
