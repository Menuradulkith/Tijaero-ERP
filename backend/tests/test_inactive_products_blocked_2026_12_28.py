"""An inactive product cannot be used in any new document (quotation, order, coupon, supplier link, ...)."""
import uuid
from datetime import date, timedelta

import pytest

from tests.test_qa_audit_fixes_2026_11_03_sales import C, Q, S, _sent_quote, _order, shop  # noqa: F401

P = "/api/v1/purchasing"
M = "/api/v1/manufacturing"
SUP = "/api/v1/support"


def _off(db, product):
    product.active = False
    db.flush()


def _refused(r):
    assert r.status_code == 400, r.text
    assert "inactive" in r.json()["detail"], r.text


def _quote_line(product, qty=1):
    return {"product_id": product.id, "quantity": qty, "selling_price": 100, "minimum_selling_price": 10,
            "warrenty_month": "12"}


def _coupon(**over):
    return {"cupon_code": f"QA-{uuid.uuid4().hex[:8]}", "discount_type": "PERCENT", "discount_value": 10,
            "valid_until_date": (date.today() + timedelta(days=30)).isoformat(), **over}


def test_sales_order(db, superclient, shop):  # noqa: F811
    _off(db, shop[2])
    _refused(superclient.post(S + "/", json=_order(shop)))


def test_quotation_create(db, superclient, shop):  # noqa: F811
    _off(db, shop[2])
    _refused(superclient.post(f"{Q}/", json={
        "branch_code": shop[0].branch_code, "customer_id": shop[1].id,
        "valid_until": (date.today() + timedelta(days=14)).isoformat(), "items": [_quote_line(shop[2])],
    }))


def test_quotation_edit(db, superclient, shop, make_product):  # noqa: F811
    r = superclient.post(f"{Q}/", json={
        "branch_code": shop[0].branch_code, "customer_id": shop[1].id,
        "valid_until": (date.today() + timedelta(days=14)).isoformat(), "items": [_quote_line(shop[2])],
    })
    assert r.status_code == 201, r.text
    url = f"{Q}/{r.json()['id']}"
    other = make_product()
    _off(db, other)
    _refused(superclient.put(url, json={"items": [_quote_line(shop[2]), _quote_line(other)]}))
    assert [i["product_id"] for i in superclient.get(url).json()["items"]] == [shop[2].id]


def test_quotation_cannot_be_sent_until_the_product_is_removed(db, superclient, shop, make_product):  # noqa: F811
    r = superclient.post(f"{Q}/", json={
        "branch_code": shop[0].branch_code, "customer_id": shop[1].id,
        "valid_until": (date.today() + timedelta(days=14)).isoformat(), "items": [_quote_line(shop[2])],
    })
    assert r.status_code == 201, r.text
    url = f"{Q}/{r.json()['id']}"
    _off(db, shop[2])
    _refused(superclient.post(f"{url}/send"))
    assert superclient.put(url, json={"items": [_quote_line(make_product())]}).status_code == 200
    assert superclient.post(f"{url}/send").status_code == 200


def test_quotation_to_order(db, superclient, shop):  # noqa: F811
    q = _sent_quote(superclient, shop)
    item_id = superclient.get(f"{Q}/{q['id']}").json()["items"][0]["id"]
    _off(db, shop[2])
    _refused(superclient.post(f"{Q}/{q['id']}/convert", json={"payment_method": "cash", "cash_amount": 100}))
    _refused(superclient.post(f"{Q}/{q['id']}/partial-so", json={"items": [{"item_id": item_id, "quantity": 1}]}))


def test_coupon(db, superclient, make_product):
    on, off = make_product(), make_product()
    r = superclient.post(f"{C}/coupons/", json=_coupon(product_ids=[on.id]))
    assert r.status_code == 201, r.text
    _off(db, off)
    _refused(superclient.post(f"{C}/coupons/", json=_coupon(product_ids=[off.id])))
    url = f"{C}/coupons/{r.json()['id']}"
    _refused(superclient.put(url, json={"product_ids": [on.id, off.id]}))
    # a product already on the coupon does not block other edits after it is made inactive
    _off(db, on)
    assert superclient.put(url, json={"product_ids": [on.id], "description": "x"}).status_code == 200


def test_supplier_link(db, superclient, make_product, make_supplier):
    p = make_product()
    _off(db, p)
    _refused(superclient.post(f"{P}/suppliers/{make_supplier().id}/products", json={"product_id": p.id, "cost_price": 90}))


def test_support_job_item(db, superclient, superuser, make_branch, make_product):
    on, off = make_product(), make_product()
    _off(db, off)
    t = superclient.post(f"{SUP}/tickets", json={
        "job_type": "repair", "date": str(date.today()), "contact_person": "QA",
        "branch_code": make_branch().branch_code, "assigned_user_id": superuser[0].id})
    assert t.status_code == 201, t.text
    body = {"fault_type": "x", "job_status": "pending", "quantity": 1, "customer_support_id": t.json()["id"]}
    _refused(superclient.post(f"{SUP}/job-items", json={**body, "product_id": off.id}))
    r = superclient.post(f"{SUP}/job-items", json={**body, "product_id": on.id})
    assert r.status_code == 201, r.text
    _refused(superclient.put(f"{SUP}/job-items/{r.json()['id']}", json={**body, "product_id": off.id}))
    _off(db, on)  # the job already open on it can still be finished
    r = superclient.put(f"{SUP}/job-items/{r.json()['id']}", json={**body, "product_id": on.id, "quantity": 2})
    assert r.status_code == 200, r.text


def test_pickers_only_offer_active_products(db, superclient, make_product):
    p = make_product()
    _off(db, p)
    r = superclient.get("/api/v1/inventory/products/", params={"active_only": True, "limit": 100000})
    assert p.id not in {x["id"] for x in r.json()}
    r = superclient.get("/api/v1/common/reference-data", params={"include": "products", "products_limit": 5000})
    if r.status_code == 200:
        assert p.id not in {x["id"] for x in r.json()["products"]}


def test_helper_names_every_inactive_product(db, make_product):
    from fastapi import HTTPException

    from app.modules.products.active import ensure_products_active

    a, b, c = make_product(), make_product(), make_product()
    _off(db, a)
    _off(db, b)
    ensure_products_active(db, [c.id, None], "use")
    with pytest.raises(HTTPException) as e:
        ensure_products_active(db, [a.id, b.id, c.id], "use")
    assert a.name in e.value.detail and b.name in e.value.detail and c.name not in e.value.detail
