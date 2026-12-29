"""Product catalog: BOM loops saved at the same time, HS codes with / without dots, and
activating a product whose category or brand is inactive."""
import threading

import pytest
from sqlalchemy.orm import sessionmaker

from tests.conftest import _unique  # noqa: F401
from tests.test_catalog_validation import B, _prod, brand, cat  # noqa: F401
from tests.test_product_activation_2026_12_28 import SLUG, _activate, _add, _confirm, _draft, product  # noqa: F401
from tests.test_product_bom_structure_2026_11_21 import _detail, _mat, _save, _step, default_center  # noqa: F401
from tests.test_product_design_brief_2026_11_20 import make_item  # noqa: F401


def test_loop_check_waits_for_other_bom_saves(db, _connection, superclient, make_product, make_item):  # noqa: F811
    """While another BOM save holds the loop lock, this one must wait for it instead of checking old data."""
    from app.core.concurrency import advisory_xact_lock

    p, own, part = make_product(), make_item("OWN"), make_item("PART")
    p.material_id = own.id
    _detail(db, p, part)
    other = sessionmaker(bind=_connection.engine)()
    released = threading.Event()
    try:
        advisory_xact_lock(other, "bom_structure_loop")

        def _release():
            released.set()
            other.rollback()

        timer = threading.Timer(1.0, _release)
        timer.start()
        r = _save(superclient, p, [_step("Root", _mat(part))])
        assert r.status_code == 200, r.text
        assert released.is_set()  # it did not finish before the other save did
        timer.join()
    finally:
        other.close()


def test_hs_code_is_the_same_with_or_without_dots(superclient):
    import random

    n = f"{random.randint(0, 999999):06d}"
    dotted = f"9{n[:3]}.{n[3:5]}.{n[5]}7"
    r = superclient.post(f"{B}/hs-codes/", json={"code": dotted})
    assert r.status_code == 201, r.text
    again = superclient.post(f"{B}/hs-codes/", json={"code": dotted.replace(".", "")})
    assert again.status_code == 409 and dotted in again.json()["detail"]


@pytest.mark.parametrize("kind", ["categories", "brands"])
def test_no_activation_in_an_inactive_category_or_brand(db, superclient, product, cat, brand, kind):  # noqa: F811
    _add(db, product, "confirmed", *SLUG)
    url = f"{B}/{kind}/{(cat if kind == 'categories' else brand)['id']}"
    assert superclient.put(url, json={"active": False}).status_code == 200
    r = _activate(superclient, product)
    assert r.status_code == 400 and "inactive" in r.json()["detail"]
    assert superclient.put(url, json={"active": True}).status_code == 200
    assert _activate(superclient, product).json()["active"] is True


def test_last_confirm_keeps_product_inactive_in_an_inactive_category(db, superclient, product, cat, make_item):  # noqa: F811
    _add(db, product, "confirmed", "Design Detail", "BOM Structure")
    _draft(db, product, "Design Brief", make_item("TAG"))
    assert superclient.put(f"{B}/categories/{cat['id']}", json={"active": False}).status_code == 200
    r = _confirm(superclient, product, "Design Brief")
    assert r.status_code == 200 and r.json()["status"] == "confirmed"
    assert superclient.get(f"{B}/products/{product['id']}").json()["active"] is False
