"""Products made without an Item Catalog item (2026-12-25).

Items (carton, tape) are consumed by production; the output is the product's own stock
(sales_stock rows with only product_id), shown on Warehouse > Product Stock and reduced by
sales. Warehouse > Stock shows only the items.
No item is created for the product and it is not linked to one."""
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from app.common.enums import StockStatus
from app.modules.inventory.models import SalesStock
from app.modules.manufacturing import models as m
from app.modules.manufacturing.planning import MrpService
from app.modules.materials.models import Material
from tests.conftest import allow_orders, mfg_item, purchasable_item
from tests.test_purchasing_items_2026_11_20 import _create_po, _receive

M = "/api/v1/manufacturing"
S = "/api/v1/sales"
A = "/api/v1/common/approvals"
W = "/api/v1/inventory/warehouse-stock"
DATES = {"planned_start_date": date.today().isoformat(), "planned_end_date": date.today().isoformat()}


@pytest.fixture
def shop(db, superclient, make_branch, make_location, make_supplier, make_product):
    """A boxed product packed from 1 carton and 2 tapes; 100 of each item bought in."""
    branch = make_branch()
    loc = make_location(branch=branch)
    sup = make_supplier()
    w = dict(branch=branch, location=loc, supplier=sup)
    carton = purchasable_item(db, sup, 10, tracking_type="none", preferred=True, name=f"Carton {loc.id}")
    tape = purchasable_item(db, sup, 2, tracking_type="none", preferred=True, name=f"Tape {loc.id}")
    po = _create_po(superclient, w, [{"material_id": carton.id, "quantity": 100}, {"material_id": tape.id, "quantity": 100}])
    _receive(superclient, w, po, [{"purchasing_order_items_id": i["id"], "quantity": 100} for i in po["items"]])
    product = make_product(cost_price=14, name=f"Boxed soap {loc.id}")
    assert product.material_id is None
    return dict(w, carton=carton, tape=tape, product=product, items=db.query(Material).count())


def _bom(superclient, shop, activate=True, **over):
    body = {"product_id": shop["product"].id, "output_quantity": 1,
            "items": [{"material_id": shop["carton"].id, "quantity": 1}, {"material_id": shop["tape"].id, "quantity": 2}]}
    r = superclient.post(f"{M}/boms", json={**body, **over})
    assert r.status_code == 201, r.text
    if not activate:
        return r.json()
    r = superclient.post(f"{M}/boms/{r.json()['id']}/activate")
    assert r.status_code == 200, r.text
    return r.json()


def _produce(superclient, shop, qty):
    r = superclient.post(f"{M}/orders", json={"product_id": shop["product"].id, "planned_quantity": qty,
                                             "branch_code": shop["branch"].branch_code, **DATES})
    assert r.status_code == 201, r.text
    o = r.json()
    r = superclient.post(f"{M}/orders/{o['id']}/release")
    assert r.status_code == 200, r.text
    r = superclient.post(f"{M}/orders/{o['id']}/issue-materials", json={"lines": [
        {"material_id": x["id"], "quantity": x["required_quantity"]} for x in r.json()["materials"]]})
    assert r.status_code == 200, r.text
    r = superclient.post(f"{M}/orders/{o['id']}/output", json={"quantity": qty})
    assert r.status_code == 200, r.text
    return r.json()


def _stock_page(superclient, shop, code):
    r = superclient.get(f"{W}/on-hand", params={"branch_code": shop["branch"].branch_code, "q": code})
    assert r.status_code == 200, r.text
    return r.json()["items"]


def _on_hand(superclient, shop, code):
    return sum(D(str(i["on_hand"])) for i in _stock_page(superclient, shop, code))


def _quote(superclient, shop, customer, qty):
    r = superclient.post(f"{S}/quotes/", json={
        "branch_code": shop["branch"].branch_code, "customer_id": customer.id,
        "valid_until": (date.today() + timedelta(days=14)).isoformat(),
        "items": [{"product_id": shop["product"].id, "quantity": qty, "selling_price": 90,
                   "minimum_selling_price": 60, "warrenty_month": "0"}]})
    assert r.status_code == 201, r.text
    q = r.json()
    assert superclient.post(f"{S}/quotes/{q['id']}/send").status_code == 200
    allow_orders(q["id"])  # an older quotation: orders can still be made from it
    return superclient.get(f"{S}/quotes/{q['id']}").json()["items"][0]["id"]


def _no_item_created(db, shop):
    db.refresh(shop["product"])
    return shop["product"].material_id is None and db.query(Material).count() == shop["items"]


# ───────────────────────────── produce -> stock -> sell ─────────────────────────────
def test_production_adds_product_stock_and_a_sale_reduces_it(db, superclient, superuser, shop, make_customer):
    product = shop["product"]
    bom = _bom(superclient, shop)
    assert (bom["product_id"], bom["material_id"], bom["is_default"]) == (product.id, None, True)
    o = _produce(superclient, shop, 10)
    assert (o["product_id"], o["material_id"], o["product_name"]) == (product.id, None, product.name)

    # items went down, the product went up, on the page the user looks at
    assert _on_hand(superclient, shop, shop["carton"].item_code) == 90
    assert _on_hand(superclient, shop, shop["tape"].item_code) == 80
    page = _stock_page(superclient, shop, product.item_code)
    assert len(page) == 1 and D(str(page[0]["on_hand"])) == 10
    assert (page[0]["product_id"], page[0]["material_id"], page[0]["item_name"]) == (product.id, None, product.name)
    row = db.query(SalesStock).filter(SalesStock.production_order_id == o["id"]).one()
    assert (row.product_id, row.material_id, row.status) == (product.id, None, StockStatus.AVAILABLE)

    r = superclient.post(f"{S}/", json={
        "branch_code": shop["branch"].branch_code, "customer_id": make_customer().id, "sale_rep_id": superuser[0].id,
        "payment_method": "cash", "cash_amount": 400,
        "items": [{"product_id": product.id, "quantity": 4, "selling_price": 100, "minimum_selling_price": 1,
                   "warrenty_month": "12"}]})
    assert r.status_code == 201, r.text
    assert _on_hand(superclient, shop, product.item_code) == 6
    moves = superclient.get(f"{W}/movements", params={"product_id": product.id}).json()["items"]
    assert "production_output" in {x["movement_type"] for x in moves}
    assert sum(D(str(x["on_hand_change"] or 0)) for x in moves) == 6
    assert _no_item_created(db, shop)


# ───────────────────────────── BOMs ─────────────────────────────
class TestBom:
    def test_exactly_one_of_product_and_item(self, superclient, shop):
        lines = [{"material_id": shop["carton"].id, "quantity": 1}]
        for made in ({}, {"product_id": shop["product"].id, "material_id": shop["tape"].id}):
            r = superclient.post(f"{M}/boms", json={**made, "items": lines})
            assert r.status_code == 422 and "Choose what to make" in r.text

    def test_versions_and_default_are_per_product(self, superclient, shop, make_product):
        first = _bom(superclient, shop)
        dup = superclient.post(f"{M}/boms", json={"product_id": shop["product"].id,
                                                 "items": [{"material_id": shop["carton"].id, "quantity": 1}]})
        assert dup.status_code == 400 and "already has a BOM version" in dup.json()["detail"]
        other = _bom(superclient, dict(shop, product=make_product()))
        copy = superclient.post(f"{M}/boms/{first['id']}/copy", json={"version": "2"})
        assert copy.status_code in (200, 201), copy.text
        assert (copy.json()["product_id"], copy.json()["material_id"]) == (shop["product"].id, None)
        superclient.post(f"{M}/boms/{copy.json()['id']}/activate")
        assert superclient.post(f"{M}/boms/{copy.json()['id']}/set-default").status_code == 200
        assert superclient.get(f"{M}/boms/{first['id']}").json()["is_default"] is False
        assert superclient.get(f"{M}/boms/{other['id']}").json()["is_default"] is True  # another product's

    def test_list_finds_it_by_product_and_name(self, superclient, shop):
        bom = _bom(superclient, shop)
        for params in ({"product_id": shop["product"].id}, {"q": shop["product"].name}):
            assert [b["id"] for b in superclient.get(f"{M}/boms", params=params).json()] == [bom["id"]]

    def test_first_active_bom_moves_a_new_serial_product_to_batch(self, db, superclient, shop):
        shop["product"].tracking_type = "serial"
        db.flush()
        _bom(superclient, shop)
        db.refresh(shop["product"])
        assert shop["product"].tracking_type == "batch"

    def test_service_and_inactive_products_are_refused(self, db, superclient, shop):
        body = {"product_id": shop["product"].id, "items": [{"material_id": shop["carton"].id, "quantity": 1}]}
        shop["product"].item_type = "service"
        db.flush()
        r = superclient.post(f"{M}/boms", json=body)
        assert r.status_code == 400 and "service" in r.json()["detail"]
        shop["product"].item_type, shop["product"].active = "stock_item", False
        db.flush()
        r = superclient.post(f"{M}/boms", json=body)
        assert r.status_code == 400 and "inactive" in r.json()["detail"]

    def test_linked_product_is_made_as_its_item(self, db, superclient, shop):
        item_id = mfg_item(db, shop["product"])
        assert _bom(superclient, shop)["material_id"] == item_id
        o = _produce(superclient, shop, 2)
        assert o["material_id"] == item_id
        row = db.query(SalesStock).filter(SalesStock.production_order_id == o["id"]).one()
        assert (row.material_id, row.product_id) == (item_id, shop["product"].id)


# ───────────────────────────── orders / planning ─────────────────────────────
class TestOrders:
    def test_needs_an_active_bom_of_that_product(self, superclient, shop, make_product):
        body = {"product_id": shop["product"].id, "planned_quantity": 1, "branch_code": shop["branch"].branch_code, **DATES}
        r = superclient.post(f"{M}/orders", json=body)
        assert r.status_code == 400 and "no approved BOM Structure" in r.json()["detail"]
        other = _bom(superclient, dict(shop, product=make_product()))
        r = superclient.post(f"{M}/orders", json={**body, "bom_id": other["id"]})
        assert r.status_code == 400 and "different product" in r.json()["detail"]

    def test_quality_hold_then_pass(self, db, superclient, shop):
        shop["product"].requires_qc = True
        db.flush()
        _bom(superclient, shop)
        o = _produce(superclient, shop, 3)
        assert o["qc_on_hold_quantity"] == 3
        out = db.query(m.MfgProductionOutput).filter(m.MfgProductionOutput.order_id == o["id"]).one()
        r = superclient.post(f"{M}/orders/{o['id']}/quality", json={
            "output_id": out.id, "passed_quantity": 2, "failed_quantity": 1, "remark": "Torn"})
        assert r.status_code == 200, r.text
        rows = db.query(SalesStock).filter(SalesStock.production_order_id == o["id"]).all()
        assert sorted((x.status, x.quantity, x.product_id) for x in rows) == sorted([
            (StockStatus.AVAILABLE, 2, shop["product"].id), (StockStatus.DAMAGED, 1, shop["product"].id)])

    def test_from_quotation_reserves_the_products_output(self, db, superclient, shop, make_customer):
        _bom(superclient, shop)
        qi = _quote(superclient, shop, make_customer(), 3)
        demand = superclient.get(f"{M}/quote-demand", params={"branch_code": shop["branch"].branch_code}).json()
        assert next(d for d in demand if d["quote_item_id"] == qi)["has_bom"]
        r = superclient.post(f"{M}/orders/from-quote", json={"quote_item_id": qi})
        assert r.status_code == 201, r.text
        o = r.json()
        assert (o["product_id"], o["material_id"]) == (shop["product"].id, None)
        superclient.post(f"{M}/orders/{o['id']}/release")
        assert superclient.post(f"{M}/orders/{o['id']}/output", json={"quantity": 3}).status_code == 200
        row = db.query(SalesStock).filter(SalesStock.production_order_id == o["id"]).one()
        assert (row.status, row.reserved_for_quote_item_id, row.product_id) == (StockStatus.RESERVED, qi, shop["product"].id)
        assert _no_item_created(db, shop)

    def test_mrp_plans_the_product_and_its_components(self, db, superclient, shop, make_customer):
        _bom(superclient, shop)
        _produce(superclient, shop, 5)
        _quote(superclient, shop, make_customer(), 105)
        branch = shop["branch"].branch_code

        def lines():
            r = superclient.get(f"{M}/mrp", params={"branch_code": branch})
            assert r.status_code == 200, r.text
            rows = r.json()
            return rows["items"] if isinstance(rows, dict) else rows
        rows = lines()
        line = next(x for x in rows if x["product_id"] == shop["product"].id)
        assert (line["material_id"], line["on_hand_quantity"], line["suggested_quantity"]) == (None, 5, 100)
        assert line["suggested_action"] == "produce"
        # 100 to make: 100 cartons (95 left) and 200 tapes (90 left)
        items = {x["material_id"]: x["suggested_quantity"] for x in rows}
        assert (items[shop["carton"].id], items[shop["tape"].id]) == (5, 110)
        r = superclient.post(f"{M}/mrp/production-orders", json={"branch_code": branch, "lines": [
            {"product_id": shop["product"].id, "quantity": 100, **DATES}]})
        assert r.status_code == 201, r.text
        assert r.json()["documents"][0]["product_id"] == shop["product"].id
        after = {(x["material_id"], x["product_id"]): x for x in MrpService(db).run(branch_codes=[branch])}
        assert after[(None, shop["product"].id)]["suggested_quantity"] == 0
        assert after[(shop["tape"].id, None)]["suggested_quantity"] == 110  # now the order's demand
        r = superclient.post(f"{M}/mrp/purchase-orders", json={"branch_code": branch, "lines": [
            {"product_id": shop["product"].id, "quantity": 1, "supplier_id": shop["supplier"].id}]})
        assert r.status_code == 400 and "cannot be bought" in r.json()["detail"]
        assert _no_item_created(db, shop)


# ───────────────────────────── Stock (items) / Product Stock pages ─────────────────────────────
def test_stock_page_shows_items_and_product_stock_page_shows_products(db, superclient, shop, make_product):
    """A product linked to an item (every product stocked before s142) is product stock too,
    unless its item is also used to make products."""
    _bom(superclient, shop)
    _produce(superclient, shop, 5)
    linked = make_product(cost_price=14, name="Linked soap")
    linked_item = mfg_item(db, linked)
    _bom(superclient, dict(shop, product=linked))
    _produce(superclient, dict(shop, product=linked), 2)
    branch = shop["branch"].branch_code

    def names(kind=None, **params):
        r = superclient.get(f"{W}/on-hand", params={"branch_code": branch, **({"kind": kind} if kind else {}), **params})
        assert r.status_code == 200, r.text
        assert r.json()["total"] == len(r.json()["items"])
        return {i["item_name"] for i in r.json()["items"]}

    items, products = {shop["carton"].name, shop["tape"].name}, {shop["product"].name, db.get(Material, linked_item).name}
    assert (names("items"), names("products"), names()) == (items, products, items | products)
    # each page filters by its own kind of category
    assert names("items", category_id=shop["carton"].category_id) == {shop["carton"].name}
    assert names("products", category_id=shop["product"].category_id) == {shop["product"].name}
    assert names("products", category_id=linked.category_id) == {db.get(Material, linked_item).name}
    # an item that is sold as a product and also used in a BOM is an item
    linked_carton = make_product(name="Carton for sale")
    linked_carton.material_id = shop["carton"].id
    db.flush()
    assert (names("items"), names("products")) == (items, products)
    assert superclient.get(f"{W}/on-hand", params={"kind": "x"}).status_code == 422
