"""Purchase, sales and production orders are not made from quotations, not even confirmed ones."""
from datetime import date, timedelta

import pytest

from app.modules.manufacturing.planning import MrpService
from app.modules.purchasing.models import PurchasingOrder
from app.modules.sales.models import Invoice
from tests.test_quote_to_po import PUR, Q, _batch, _group, _qi, world  # noqa: F401  (fixture)


@pytest.fixture
def confirmed(superclient, world, make_sales_stock):  # noqa: F811
    for _ in range(3):
        make_sales_stock(product=world["product"], branch=world["branch"])
    r = superclient.post(f"{Q}/", json={
        "branch_code": world["branch"].branch_code, "customer_id": world["customer"].id,
        "valid_until": (date.today() + timedelta(days=14)).isoformat(),
        "items": [{"product_id": world["product"].id, "quantity": 2, "selling_price": 300,
                   "minimum_selling_price": 100, "warrenty_month": "12"}]})
    assert r.status_code == 201, r.text
    for action in ("send", "confirm"):
        assert superclient.post(f"{Q}/{r.json()['id']}/{action}").status_code == 200
    return superclient.get(f"{Q}/{r.json()['id']}").json()


def test_no_order_can_be_made(db, superclient, superuser, world, confirmed):  # noqa: F811
    url, item = f"{Q}/{confirmed['id']}", confirmed["items"][0]["id"]
    before = db.query(Invoice).count(), db.query(PurchasingOrder).count()
    order = {"branch_code": world["branch"].branch_code, "customer_id": world["customer"].id, "sale_rep_id": superuser[0].id,
             "payment_method": "cash", "cash_amount": 600, "source_quote_id": confirmed["id"],
             "items": [{"product_id": world["product"].id, "quantity": 2, "selling_price": 300,
                        "minimum_selling_price": 100, "warrenty_month": "12"}]}
    tries = {
        "sales order": superclient.post("/api/v1/sales/", json=order),
        "convert": superclient.post(f"{url}/convert", json={"payment_method": "cash", "cash_amount": 600}),
        "part of it": superclient.post(f"{url}/partial-so", json={"items": [{"item_id": item, "quantity": 1}]}),
        "mark as ordered": superclient.post(f"{url}/mark-so-created", json={"product_ids": [world["product"].id]}),
        "purchase order": _batch(superclient, _group(world, confirmed)),
        "purchase queue": superclient.post(f"{PUR}/procurement-queue", json={"items": [_qi(world, confirmed)]}),
        "production order": superclient.post("/api/v1/manufacturing/orders/from-quote", json={"quote_item_id": item}),
    }
    assert {name: r.status_code for name, r in tries.items()} == dict.fromkeys(tries, 400)
    db.expire_all()
    assert (db.query(Invoice).count(), db.query(PurchasingOrder).count()) == before
    assert superclient.get(url).json()["status"] == "confirmed"


def test_it_is_not_planning_demand(db, world, confirmed):  # noqa: F811
    rows = MrpService(db).run(branch_codes=[world["branch"].branch_code])
    assert not any(r["quote_demand"] for r in rows)
