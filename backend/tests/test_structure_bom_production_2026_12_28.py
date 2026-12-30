"""Production from the approved product BOM Structure (2026-12-28): approving it makes the BOM that production
orders and MRP use; there is no separate Manufacturing BOM page any more."""
from datetime import date
from decimal import Decimal as D

import pytest

from app.modules.manufacturing import models as m
from app.modules.manufacturing.planning import default_boms, default_product_boms
from app.modules.manufacturing.structure_bom import sync_structure_bom
from tests.conftest import mfg_item
from tests.test_product_bom_structure_2026_11_21 import (  # noqa: F401
    _approved, _decide, _detail, _mat, _save, _step, default_center,
)
from tests.test_product_design_brief_2026_11_20 import make_item  # noqa: F401

M = "/api/v1/manufacturing"
TODAY = date.today().isoformat()


def _order(c, branch, qty=10, **part):
    return c.post(f"{M}/orders", json={**part, "planned_quantity": qty, "branch_code": branch.branch_code,
                                       "planned_start_date": TODAY, "planned_end_date": TODAY})


def _boms(db, product):
    return db.query(m.MfgBOM).filter(m.MfgBOM.product_id == product.id).all()


@pytest.fixture
def centers(db):
    rows = []
    for n, kw in enumerate((dict(labor_rate_per_hour=60), dict(is_outside=True))):
        wc = m.MfgWorkCenter(code=f"ZZWC{n}", name=f"Center {n}", active=True, capacity=1, efficiency_pct=100, **kw)
        db.add(wc)
        rows.append(wc)
    db.flush()
    return rows


def test_order_is_built_from_the_approved_structure(
    db, superclient, make_branch, make_product, make_item, centers,  # noqa: F811
):
    p, branch = make_product(cost_price=0), make_branch()
    box, cloth, tag = make_item(), make_item(), make_item()
    _detail(db, p, box, cloth, tag)
    sew, dye = centers
    r = _save(superclient, p, [
        _step("Packing", _mat(box)),
        _step("Sewing", _mat(tag, 3), quantity=2, work_center_id=sew.id, minutes_per_unit=2, setup_minutes=5),
        _step("Dyeing", _mat(cloth, 0.5, scrap_pct=10), quantity=4, work_center_id=dye.id, outside_unit_cost=7),
    ])
    assert r.status_code == 200, r.text
    assert "no approved BOM Structure" in _order(superclient, branch, product_id=p.id).json()["detail"]
    assert not _boms(db, p)  # pending is not approved
    assert _decide(superclient, p).status_code == 200

    (bom,) = _boms(db, p)
    assert (bom.status, bom.is_default, bom.structure_id) == ("active", True, superclient.get(
        f"/api/v1/inventory/products/{p.id}/bom-structure").json()["id"])
    # Per product: Sewing x2, Dyeing x2x4
    assert {i.material_id: (i.quantity, i.scrap_pct) for i in bom.items} == {
        box.id: (D(1), D(0)), tag.id: (D(6), D(0)), cloth.id: (D(4), D(10))}
    assert [o.name for o in bom.operations] == ["Dyeing", "Sewing", "Packing"]  # working order
    # items cost 10 each: box 10 + tag 60 + cloth 44, labour 7 min x 60/h, dyeing 7; the product had no cost
    db.refresh(p)
    assert p.cost_price == D("128")

    r = _order(superclient, branch, product_id=p.id)
    assert r.status_code == 201, r.text
    o = r.json()
    assert o["bom_id"] == bom.id
    assert {x["material_id"]: x["required_quantity"] for x in o["materials"]} == {box.id: 10, tag.id: 60, cloth.id: 44}
    assert [(x["name"], float(x["planned_minutes"])) for x in o["operations"]][1] == ("Sewing", 25)
    assert superclient.post(f"{M}/orders/{o['id']}/release").status_code == 200
    assert default_product_boms(db, [p.id])[p.id].id == bom.id  # MRP
    assert sync_structure_bom(db, p.id, 1).id == bom.id and len(_boms(db, p)) == 1  # once


def test_rejected_makes_none_and_approval_refreshes_the_cost(db, superclient, make_product, make_item):  # noqa: F811
    p, item = make_product(cost_price=33), make_item()
    _detail(db, p, item)
    _save(superclient, p, [_step("Root", _mat(item))])
    assert _decide(superclient, p, False, "No").status_code == 200
    db.refresh(p)
    assert not _boms(db, p) and p.cost_price == 33
    version = superclient.get(f"/api/v1/inventory/products/{p.id}/bom-structure").json()["version"]
    assert _save(superclient, p, [_step("Root", _mat(item))], version=version).status_code == 200
    _approved(superclient, p)
    db.refresh(p)
    assert len(_boms(db, p)) == 1 and p.cost_price == 10  # the approved BOM: one item at 10


def test_replaces_the_old_default_but_its_drafts_still_release(
    db, superclient, make_branch, make_product, make_item,  # noqa: F811
):
    p, old_part, new_part, branch = make_product(), make_item(), make_item(), make_branch()
    made = mfg_item(db, p)
    r = superclient.post(f"{M}/boms", json={"material_id": made, "output_quantity": 1,
                                            "items": [{"material_id": old_part.id, "quantity": 1}]})
    old = r.json()["id"]
    assert superclient.post(f"{M}/boms/{old}/activate").status_code == 200
    draft = _order(superclient, branch, material_id=made).json()
    _detail(db, p, new_part)
    assert _save(superclient, p, [_step("Root", _mat(new_part))]).status_code == 200
    _approved(superclient, p)
    db.expire_all()
    bom = default_boms(db, [made])[made]
    assert bom.id != old and bom.structure_id and db.get(m.MfgBOM, old).is_default is False
    o = _order(superclient, branch, product_id=p.id).json()
    assert [x["material_id"] for x in o["materials"]] == [new_part.id]
    assert superclient.post(f"{M}/orders/{draft['id']}/release").status_code == 200


def test_linking_the_product_to_an_item_later_keeps_it_producible(
    db, superclient, make_branch, make_product, make_item,  # noqa: F811
):
    p, part, stock_item, branch = make_product(), make_item(), make_item(), make_branch()
    _detail(db, p, part)
    _save(superclient, p, [_step("Root", _mat(part, 2))])
    _approved(superclient, p)
    url = f"/api/v1/inventory/products/{p.id}"
    r = superclient.put(url, json={"material_id": stock_item.id})
    assert r.status_code == 200, r.text
    r = _order(superclient, branch, product_id=p.id)
    assert r.status_code == 201, r.text
    assert r.json()["material_id"] == stock_item.id and r.json()["materials"][0]["required_quantity"] == 20
