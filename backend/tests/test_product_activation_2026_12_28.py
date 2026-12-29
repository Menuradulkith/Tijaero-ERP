"""A product can only be made active once its Design Brief, Design Detail and BOM Structure are all confirmed."""
import pytest

from app.modules.products.bom_structure_models import ProductBomStructure
from app.modules.products.design_brief_models import ProductDesignBrief
from app.modules.products.design_detail_models import ProductDesignDetail
from tests.test_product_bom_structure_2026_11_21 import _CENTER, default_center  # noqa: F401
from tests.test_catalog_validation import B, _prod, brand, cat  # noqa: F401
from tests.test_product_design_brief_2026_11_20 import make_item  # noqa: F401

DOCS = (
    (ProductDesignBrief, "Design Brief"),
    (ProductDesignDetail, "Design Detail"),
    (ProductBomStructure, "BOM Structure"),
)


@pytest.fixture
def product(superclient, cat, brand):  # noqa: F811
    r = superclient.post(f"{B}/products/", json=_prod(cat, brand, active=True, website_active=True, website_price=200))
    assert r.status_code == 201, r.text
    return r.json()


def _activate(c, p, **extra):
    return c.put(f"{B}/products/{p['id']}", json={"active": True, **extra})


def _add(db, p, status, *labels):
    for model, label in DOCS:
        if label in labels:
            db.add(model(product_id=p["id"], status=status))
    db.flush()


def test_new_product_always_starts_inactive(product):
    assert product["active"] is False and product["website_active"] is False


def test_activation_lists_every_missing_tab(superclient, product):
    r = _activate(superclient, product)
    assert r.status_code == 400
    assert all(label in r.json()["detail"] for _, label in DOCS)
    assert superclient.get(f"{B}/products/{product['id']}").json()["active"] is False


@pytest.mark.parametrize("missing", [label for _, label in DOCS])
@pytest.mark.parametrize("state", [None, "draft", "pending", "rejected"])
def test_each_tab_must_be_confirmed(db, superclient, product, missing, state):
    if state == "pending" and missing != "BOM Structure":
        pytest.skip("only the BOM Structure is sent for approval")
    _add(db, product, "confirmed", *[label for _, label in DOCS if label != missing])
    if state:
        _add(db, product, state, missing)
    r = _activate(superclient, product)
    assert r.status_code == 400
    assert [label for _, label in DOCS if label in r.json()["detail"]] == [missing]


def test_all_confirmed_can_be_activated(db, superclient, product):
    _add(db, product, "confirmed", *[label for _, label in DOCS])
    r = _activate(superclient, product)
    assert r.status_code == 200, r.text
    assert r.json()["active"] is True


def test_inactive_product_can_still_be_edited(superclient, product):
    r = superclient.put(f"{B}/products/{product['id']}", json={"active": False, "description": "Changed"})
    assert r.status_code == 200, r.text


def test_already_active_product_is_not_affected(superclient, make_product):
    p = make_product()
    r = superclient.put(f"{B}/products/{p.id}", json={"active": True, "description": "Changed"})
    assert r.status_code == 200, r.text
    assert r.json()["active"] is True


# ── the last confirm makes the product active ──
SLUG = {"Design Brief": "design-brief", "Design Detail": "design-detail", "BOM Structure": "bom-structure"}


def _draft(db, p, label, item):
    """A draft document with one line, ready to be confirmed."""
    from app.modules.products.bom_structure_models import ProductBomStep
    from app.modules.products.design_brief_models import ProductDesignBriefLine
    from app.modules.products.design_detail_models import ProductDesignDetailLine

    line = {"material_id": item.id, "item_code": item.item_code, "item_name": item.name, "sort_order": 0}
    if label == "Design Brief":
        doc = ProductDesignBrief(product_id=p["id"], status="draft", lines=[ProductDesignBriefLine(**line)])
    elif label == "Design Detail":
        doc = ProductDesignDetail(product_id=p["id"], status="draft", lines=[ProductDesignDetailLine(quantity=1, **line)])
    else:
        doc = ProductBomStructure(product_id=p["id"], status="draft", steps=[ProductBomStep(name="Cutting", sort_order=0)])
    db.add(doc)
    db.flush()


def _confirm(c, p, label):
    """Confirm a tab; the BOM Structure is saved (which sends it for approval) and approved instead."""
    url = f"{B}/products/{p['id']}/{SLUG[label]}"
    if label == "BOM Structure":
        r = c.put(url, json={"expected_version": c.get(url).json()["version"], "steps": [{"name": "Cutting", "work_center_id": _CENTER["id"]}]})
        assert r.status_code == 200, r.text
        assert c.get(f"{B}/products/{p['id']}").json()["active"] is False  # sending it is not enough
        return c.post(f"/api/v1/common/approvals/{r.json()['approval_id']}/approve", json={})
    return c.post(f"{url}/confirm", json={"expected_version": c.get(url).json()["version"]})


@pytest.mark.parametrize("last", list(SLUG))
def test_last_confirm_activates_the_product(db, superclient, product, make_item, last):  # noqa: F811
    from app.common.audit import AuditLog

    item = make_item("TAG")
    others = [label for label in SLUG if label != last]
    _add(db, product, "confirmed", others[0])
    for label in (others[1], last):
        _draft(db, product, label, item)
    url = f"{B}/products/{product['id']}"

    assert _confirm(superclient, product, others[1]).status_code == 200
    assert superclient.get(url).json()["active"] is False  # one tab still open
    r = _confirm(superclient, product, last)
    assert r.status_code == 200, r.text
    assert superclient.get(url).json()["active"] is True
    log = (db.query(AuditLog).filter(AuditLog.entity_type == "product", AuditLog.entity_id == product["id"])
           .order_by(AuditLog.id.desc()).first())
    assert log.changes["values"]["active"] == {"old": False, "new": True}


def test_deactivated_again_stays_inactive_until_the_user_activates(db, superclient, product):
    _add(db, product, "confirmed", *SLUG)
    url = f"{B}/products/{product['id']}"
    assert _activate(superclient, product).status_code == 200
    assert superclient.put(url, json={"active": False}).json()["active"] is False
    assert _activate(superclient, product).json()["active"] is True
