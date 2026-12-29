"""Product BOM Structure (2026-11-21, nested BOMs 2026-12-28): a root BOM with BOMs under it, each with the
materials used in it. Saving sends it for approval: pending -> confirmed (approved, locked) or rejected; multi-level through other products' structures."""
import pytest

from tests.test_product_design_brief_2026_11_20 import B, make_item  # noqa: F401


def _url(p):
    return f"{B}/products/{p.id}/bom-structure"


def _step(name, *materials, **kw):
    return {"name": name, "materials": list(materials), **kw}


def _mat(item, quantity=1, **kw):
    return {"material_id": item.id, "quantity": quantity, **kw}


def _detail(db, product, *items, status="confirmed"):
    """Give the product a Design Detail (confirmed by default) holding these items."""
    from app.modules.products.design_detail_models import ProductDesignDetail, ProductDesignDetailLine

    detail = ProductDesignDetail(product_id=product.id, status=status)
    for order, item in enumerate(items):
        detail.lines.append(ProductDesignDetailLine(
            material_id=item.id, item_code=item.item_code, item_name=item.name, quantity=1, sort_order=order,
        ))
    db.add(detail)
    db.flush()


_CENTER = {}


@pytest.fixture(autouse=True)
def default_center(db):
    """The work center `_save` gives to steps that do not name one."""
    import uuid

    _CENTER["id"] = _wc(db, f"QZ{uuid.uuid4().hex[:6].upper()}").id
    return _CENTER["id"]


def _save(c, p, steps, version=None, notes=None):
    """Steps without a parent_index are chained: each one goes under the one before it."""
    steps = [{"work_center_id": _CENTER["id"], **s} for s in steps]
    steps = [s if i == 0 or "parent_index" in s else {**s, "parent_index": i - 1} for i, s in enumerate(steps)]
    return c.put(_url(p), json={"expected_version": version, "notes": notes, "steps": steps})


def _decide(c, p, approve=True, reason=None):
    """Approve / reject the pending structure through the central approvals endpoint."""
    approval_id = c.get(_url(p)).json()["approval_id"]
    return c.post(f"/api/v1/common/approvals/{approval_id}/{'approve' if approve else 'reject'}", json={"remarks": reason})


def _reopened(c, p):
    """Reject the waiting structure so it can be saved again; returns its version."""
    assert _decide(c, p, False, "Change it").status_code == 200
    return c.get(_url(p)).json()["version"]


def _approved(c, p):
    r = _decide(c, p)
    assert r.status_code == 200, r.text
    return c.get(_url(p)).json()


def test_empty_until_first_save(superclient, make_product):
    p = make_product()
    assert superclient.get(_url(p)).json() is None
    assert superclient.get(f"{B}/products/99999999/bom-structure").status_code == 404


def test_full_lifecycle_and_lock(db, superclient, make_product, make_item):
    p = make_product()
    fabric, thread, tag, bag = make_item("FABRIC"), make_item("THREAD"), make_item("TAG"), make_item("BAG")
    _detail(db, p, fabric, thread, tag, bag)
    r = _save(superclient, p, [
        _step("Cutting", _mat(fabric, 1.25, scrap_pct=5), work_area="Cutting room", minutes_per_unit=3.5),
        _step("Sewing", _mat(thread, 0.05), instructions="Double stitch"),
        _step("Inspection"),
        _step("Packing", _mat(tag, 1), _mat(bag, 1, notes="One per piece")),
    ], notes="Standard process")
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["status"] == "pending" and s["submitted_by_name"] and s["approval_id"] and s["notes"] == "Standard process" and s["version"]
    assert [st["name"] for st in s["steps"]] == ["Cutting", "Sewing", "Inspection", "Packing"]
    cut = s["steps"][0]
    assert (cut["work_area"], cut["minutes_per_unit"], cut["sort_order"]) == ("Cutting room", 3.5, 0)
    m = cut["materials"][0]
    assert (m["item_code"], m["category_name"], m["quantity"], m["scrap_pct"]) == (
        fabric.item_code, fabric.category.name, 1.25, 5)
    assert s["steps"][2]["materials"] == [] and s["steps"][3]["materials"][1]["notes"] == "One per piece"

    assert _save(superclient, p, [_step("X")], version=s["version"]).status_code == 409  # locked while waiting
    assert _decide(superclient, p, False).status_code == 400  # a reason is needed
    assert _decide(superclient, p, False, "Add washing").status_code == 200
    r = superclient.get(_url(p))
    assert (r.json()["status"], r.json()["reject_reason"], r.json()["approval_id"]) == ("rejected", "Add washing", None)
    r = _save(superclient, p, [_step("Cutting", _mat(fabric)), _step("Washing"), _step("Packing", _mat(tag))],
              version=r.json()["version"])
    assert r.status_code == 200 and r.json()["status"] == "pending"  # waiting again
    assert r.json()["approval_id"] != s["approval_id"]
    assert [st["name"] for st in r.json()["steps"]] == ["Cutting", "Washing", "Packing"]

    s = _approved(superclient, p)
    assert s["status"] == "confirmed" and s["confirmed_by_name"] and s["reject_reason"] == "Add washing"
    assert _save(superclient, p, [_step("X")], version=s["version"]).status_code == 409


def test_save_needs_a_step_and_fresh_version(superclient, make_product):
    p = make_product()
    r = _save(superclient, p, [])
    assert r.status_code == 422 and "root BOM" in r.text
    assert superclient.get(_url(p)).json() is None
    assert _save(superclient, p, [_step("A")]).status_code == 200
    assert _save(superclient, p, [_step("A")]).status_code == 409  # stale: structure already exists


@pytest.mark.parametrize("bad", [
    {"name": ""}, {"name": "   "}, {"name": "x" * 151}, {"minutes_per_unit": -1},
    {"materials": [{"material_id": 1, "quantity": 0}]}, {"materials": [{"material_id": 1, "quantity": -2}]},
    {"materials": [{"material_id": 1, "quantity": 1, "scrap_pct": 100}]},
    {"materials": [{"material_id": 1, "quantity": 1.23456}]},
])
def test_step_validation(superclient, make_product, bad):
    p = make_product()
    assert _save(superclient, p, [{"name": "Step", **bad}]).status_code == 422


def test_duplicate_unknown_inactive_and_own_item(db, superclient, make_product, make_item):
    p, tag, off = make_product(), make_item(), make_item(active=False)
    _detail(db, p, tag)
    r = _save(superclient, p, [_step("Packing", _mat(tag), _mat(tag))])
    assert r.status_code == 400 and "only once" in r.json()["detail"]
    # nor can it be repeated in another step
    r = _save(superclient, p, [_step("A", _mat(tag)), _step("B", _mat(tag))])
    assert r.status_code == 400 and "only once" in r.json()["detail"] and tag.item_code in r.json()["detail"]
    assert _save(superclient, p, [_step("A", _mat(tag)), _step("B")]).status_code == 200
    q = make_product()
    _detail(db, q, tag, off)
    assert _save(superclient, q, [_step("A", {"material_id": 99999999, "quantity": 1})]).status_code == 400
    r = _save(superclient, q, [_step("A", _mat(off))])
    assert r.status_code == 400 and off.item_code in r.json()["detail"]
    q.material_id = tag.id
    db.flush()
    r = _save(superclient, q, [_step("A", _mat(tag))])
    assert r.status_code == 400 and "own stock item" in r.json()["detail"]


def test_multi_level_nesting_and_loop_guard(db, superclient, make_product, make_item):
    """Shirt uses the 'collar' item; the Collar product (stocked as that item) has its own structure."""
    shirt, collar = make_product(), make_product()
    collar_item, shirt_item, fabric = make_item("SEMI"), make_item("FG"), make_item("FABRIC")
    collar.material_id, shirt.material_id = collar_item.id, shirt_item.id
    _detail(db, collar, fabric, shirt_item)
    _detail(db, shirt, collar_item, fabric)
    assert _save(superclient, collar, [_step("Collar cutting", _mat(fabric, 0.2))]).status_code == 200
    r = _save(superclient, shirt, [_step("Assembly", _mat(collar_item, 1), _mat(fabric, 1))])
    assert r.status_code == 200, r.text
    collar_line, fabric_line = r.json()["steps"][0]["materials"]
    sub = collar_line["sub_structure"]
    assert sub["product_id"] == collar.id and sub["product_name"] == collar.name
    assert sub["steps"][0]["name"] == "Collar cutting" and sub["steps"][0]["materials"][0]["material_id"] == fabric.id
    assert fabric_line["sub_structure"] is None

    # The collar can't now use the shirt's item: shirt -> collar -> shirt would be a loop.
    v = _reopened(superclient, collar)
    r = _save(superclient, collar, [_step("Collar cutting", _mat(fabric, 0.2), _mat(shirt_item))], version=v)
    assert r.status_code == 400 and "loop" in r.json()["detail"]


def test_materials_only_from_confirmed_design_detail(db, superclient, make_product, make_item):
    p, q = make_product(), make_product()
    tag, other = make_item("TAG"), make_item("OTHER")
    r = _save(superclient, p, [_step("Packing", _mat(tag))])
    assert r.status_code == 400 and "Confirm the Design Detail" in r.json()["detail"]
    assert _save(superclient, p, [_step("Inspection")]).status_code == 200  # steps alone need no detail
    _detail(db, q, tag, status="draft")
    assert "Confirm the Design Detail" in _save(superclient, q, [_step("A", _mat(tag))]).json()["detail"]
    from app.modules.products.design_detail_models import ProductDesignDetail

    db.query(ProductDesignDetail).filter(ProductDesignDetail.product_id == q.id).update({"status": "confirmed"})
    db.flush()
    r = _save(superclient, q, [_step("A", _mat(tag), _mat(other))])
    assert r.status_code == 400 and other.item_code in r.json()["detail"] and tag.item_code not in r.json()["detail"]
    assert _save(superclient, q, [_step("A", _mat(tag))]).status_code == 200


def test_list_page_search_filter_counts_and_sort(db, superclient, make_product, make_item):
    a, b, c = make_product(), make_product(), make_product()
    fabric, tag = make_item("FABRIC"), make_item("TAG")
    for p in (a, b, c):
        _detail(db, p, fabric, tag)
    _save(superclient, a, [_step("Cutting", _mat(fabric), minutes_per_unit=2), _step("Packing", _mat(tag))])
    _save(superclient, b, [_step("Sewing", _mat(fabric), _mat(tag), minutes_per_unit=1.5)])
    waiting = superclient.get(f"{B}/bom-structures/paged", params={"q": b.item_code, "status": "pending"}).json()
    assert waiting["total"] == waiting["counts"]["pending"] == 1
    assert _decide(superclient, b).status_code == 200
    _save(superclient, c, [_step("Root")])
    ids = {a.id, b.id, c.id}
    L = f"{B}/bom-structures/paged"

    def rows(**params):
        r = superclient.get(L, params={"size": 200, **params})
        assert r.status_code == 200, r.text
        return r.json()

    page = rows()
    mine = {r["product_id"]: r for r in page["items"] if r["product_id"] in ids}
    assert set(mine) == ids
    ra = mine[a.id]
    assert (ra["product_code"], ra["product_name"], ra["status"]) == (a.item_code, a.name, "pending")
    assert (ra["step_count"], ra["material_count"], ra["total_minutes"]) == (2, 2, 2.0)
    assert (mine[c.id]["step_count"], mine[c.id]["material_count"], mine[c.id]["total_minutes"]) == (1, 0, None)
    assert mine[b.id]["status"] == "confirmed" and mine[b.id]["confirmed_by_name"]
    assert ra["created_by_name"] and ra["updated_at"]
    assert page["counts"]["all"] == page["total"] >= 3

    # search by code; counts follow the search, the status filter narrows only the rows
    found = rows(q=b.item_code)
    assert [r["product_id"] for r in found["items"]] == [b.id] and found["counts"]["confirmed"] == 1
    assert rows(q=b.item_code, status="draft")["total"] == 0
    assert rows(q=b.item_code, status="draft")["counts"]["confirmed"] == 1
    assert all(r["status"] == "confirmed" for r in rows(status="confirmed")["items"])
    assert rows(q="%_nothing_%")["total"] == 0  # wildcards are literal

    # newest change first by default; explicit sort and paging
    assert rows()["items"][0]["product_id"] == c.id
    by_steps = [r["step_count"] for r in rows(sort_by="step_count", order="asc")["items"]]
    assert by_steps == sorted(by_steps)
    one = superclient.get(L, params={"size": 1, "page": 1}).json()
    assert len(one["items"]) == 1 and one["pages"] == one["total"]
    assert superclient.get(L, params={"status": "bogus"}).status_code == 422
    assert superclient.get(L, params={"size": 500}).status_code == 422


def _wc(db, code, **kw):
    from app.modules.manufacturing.models import MfgWorkCenter

    wc = MfgWorkCenter(code=code, name=f"QA {code}", capacity=kw.pop("capacity", 1), **kw)
    db.add(wc)
    db.flush()
    return wc


def test_routing_fields_work_centers_and_rules(db, superclient, make_product):
    import uuid

    tag = uuid.uuid4().hex[:6].upper()
    cut = _wc(db, f"QC{tag}", labor_rate_per_hour=600, overhead_rate_per_hour=300, efficiency_pct=80,
              working_hours_per_day=8, capacity=2)
    wash = _wc(db, f"QW{tag}", is_outside=True)
    old = _wc(db, f"QO{tag}", active=False)
    p = make_product()

    # the option list holds active centers only, with their rates
    opts = {w["id"]: w for w in superclient.get(f"{B}/bom-structures/work-centers").json()}
    assert cut.id in opts and wash.id in opts and old.id not in opts
    assert (opts[cut.id]["labor_rate_per_hour"], opts[cut.id]["efficiency_pct"], opts[cut.id]["capacity"]) == (
        600.0, 80.0, 2)

    r = _save(superclient, p, [
        _step("Cutting", work_center_id=cut.id, setup_minutes=15, minutes_per_unit=2.5, workers=2, move_minutes=30,
              outside_unit_cost=99),
        _step("Washing", work_center_id=wash.id, outside_unit_cost=12.5),
        _step("Packing", work_center_id=cut.id),
    ])
    assert r.status_code == 200, r.text
    c, w, k = r.json()["steps"]
    assert (c["work_center_id"], c["setup_minutes"], c["minutes_per_unit"], c["workers"], c["move_minutes"]) == (
        cut.id, 15.0, 2.5, 2, 30.0)
    assert c["outside_unit_cost"] is None  # only kept for an outside work center
    assert c["work_center"]["code"] == cut.code and c["work_center"]["overhead_rate_per_hour"] == 300.0
    assert w["work_center"]["is_outside"] and w["outside_unit_cost"] == 12.5
    assert k["work_center"]["id"] == cut.id and k["workers"] is None

    v = _reopened(superclient, p)
    bad = _save(superclient, p, [_step("Root"), _step("Glue", work_center_id=None)], version=v)
    assert bad.status_code == 400 and bad.json()["detail"] == "Select a work center for: Glue"
    bad = _save(superclient, p, [_step("X", work_center_id=99999999)], version=v)
    assert bad.status_code == 400 and "not found" in bad.json()["detail"]
    bad = _save(superclient, p, [_step("X", work_center_id=old.id)], version=v)
    assert bad.status_code == 400 and old.code in bad.json()["detail"]
    # a center that went inactive after it was chosen can stay
    cut.active = False
    db.flush()
    assert _save(superclient, p, [_step("Cutting", work_center_id=cut.id)], version=v).status_code == 200


@pytest.mark.parametrize("bad", [
    {"setup_minutes": -1}, {"move_minutes": -0.5}, {"workers": 0}, {"workers": 1001}, {"outside_unit_cost": -1},
    {"setup_minutes": 1.234}, {"work_center_id": 0},
])
def test_routing_validation(superclient, make_product, bad):
    assert _save(superclient, make_product(), [{"name": "Step", **bad}]).status_code == 422


def test_permissions(api, make_user, make_product):
    p = make_product()
    _, view_token = make_user(permissions=[("products", "view")])
    c = api(view_token)
    assert c.get(_url(p)).status_code == 200
    assert _save(c, p, [_step("A")]).status_code == 403
    assert c.get(f"{B}/bom-structures/paged").status_code == 200
    assert c.get(f"{B}/bom-structures/work-centers").status_code == 200
    _, none_token = make_user(permissions=[])
    assert api(none_token).get(_url(p)).status_code == 403
    assert api(none_token).get(f"{B}/bom-structures/paged").status_code == 403
    assert api(none_token).get(f"{B}/bom-structures/work-centers").status_code == 403


def test_who_can_approve(db, api, superclient, make_user, make_product):
    from app.modules.common.models import Approvals

    p = make_product()
    editor = [("products", "view"), ("products", "update")]
    maker = api(make_user(permissions=[*editor, ("bom_approvals", "approve")])[1])
    assert _save(maker, p, [_step("Root")]).status_code == 200
    r = _decide(maker, p)
    assert r.status_code == 403 and "you submitted" in r.json()["detail"]  # never your own
    r = _decide(api(make_user(permissions=editor)[1]), p)
    assert r.status_code == 403 and "bom_approvals" in r.json()["detail"]
    assert superclient.get(_url(p)).json()["status"] == "pending"

    approval_id = superclient.get(_url(p)).json()["approval_id"]
    other = api(make_user(permissions=[("products", "view"), ("bom_approvals", "approve")])[1])
    assert _decide(other, p).status_code == 200
    assert other.get(_url(p)).json()["status"] == "confirmed"
    assert db.query(Approvals.status).filter(Approvals.id == approval_id).scalar() == "approved"
    assert other.post(f"/api/v1/common/approvals/{approval_id}/approve", json={}).status_code == 400  # decided once
    for gone in ("confirm", "reject", "submit"):  # no way around the approval
        assert superclient.post(f"{_url(p)}/{gone}", json={}).status_code in (404, 405)


def test_history_shows_the_approval_steps(superclient, make_product):
    p = make_product()
    _save(superclient, p, [_step("Root")])
    _approved(superclient, p)
    r = superclient.get("/api/v1/common/activity-log", params={"entity_type": "product_bom_structure", "entity_id": p.id})
    assert r.status_code == 200, r.text
    assert "Pending Approval" in r.text and "Approved" in r.text


def test_old_draft_goes_for_approval_when_saved(db, superclient, make_product, make_item):
    from app.modules.products.bom_structure_models import ProductBomMaterial, ProductBomStep, ProductBomStructure

    p, tag = make_product(), make_item()
    _detail(db, p, tag)
    row = {"material_id": tag.id, "item_code": tag.item_code, "item_name": tag.name, "quantity": 1, "sort_order": 0}
    db.add(ProductBomStructure(product_id=p.id, status="draft", steps=[
        ProductBomStep(name=n, sort_order=i, materials=[ProductBomMaterial(**row)]) for i, n in enumerate(("A", "B"))]))
    db.flush()
    db.expire_all()
    version = superclient.get(_url(p)).json()["version"]
    r = _save(superclient, p, [_step("A", _mat(tag)), _step("B", _mat(tag))], version=version)
    assert r.status_code == 400 and "only once" in r.json()["detail"]
    r = _save(superclient, p, [_step("A", _mat(tag))], version=version)
    assert r.status_code == 200 and r.json()["status"] == "pending"


def test_nested_boms_keep_their_tree_and_quantities(db, superclient, make_product, make_item):
    p = make_product()
    carton, inner, tag, envelope = make_item(), make_item(), make_item(), make_item()
    _detail(db, p, carton, inner, tag, envelope)
    tree = [
        _step("Root", _mat(carton)),
        _step("Bom 1", _mat(inner), parent_index=0, quantity=4),
        _step("Bom 2", _mat(tag), parent_index=1, quantity=2.5),
        _step("Bom 3", _mat(envelope), parent_index=0),  # a second branch under the root
    ]
    r = _save(superclient, p, tree)
    assert r.status_code == 200, r.text
    root, b1, b2, b3 = r.json()["steps"]
    assert root["parent_id"] is None and root["quantity"] == 1
    assert (b1["parent_id"], b2["parent_id"], b3["parent_id"]) == (root["id"], b1["id"], root["id"])
    assert (b1["quantity"], b2["quantity"], b3["quantity"]) == (4, 2.5, 1)
    # saving again replaces the whole tree
    r = _save(superclient, p, tree[:2], version=_reopened(superclient, p))
    assert r.status_code == 200, r.text
    root, b1 = r.json()["steps"]
    assert b1["parent_id"] == root["id"]
    assert _approved(superclient, p)["steps"][1]["parent_id"] == root["id"]


@pytest.mark.parametrize("steps", [
    [_step("A", parent_index=0)],  # the first one must be the root
    [_step("A"), _step("B", parent_index=None)],  # second root
    [_step("A"), _step("B", parent_index=1)],  # under itself
    [_step("A"), _step("B", parent_index=2), _step("C", parent_index=0)],  # under a later one
    [_step("A"), _step("B", parent_index=-1)],
    [_step("A"), _step("B", parent_index=0, quantity=0)],
    [_step("A", quantity=2)],  # the root is for one product
])
def test_tree_validation(superclient, make_product, steps):
    assert _save(superclient, make_product(), steps).status_code == 422


def test_work_center_defaults_are_saved_and_offered_to_the_bom(superclient):
    import uuid

    W = "/api/v1/manufacturing/work-centers"
    body = {"code": f"QD{uuid.uuid4().hex[:6]}", "name": "QA defaults", "is_outside": True, "default_setup_minutes": 15,
            "default_move_minutes": 7.5, "default_workers": 3, "default_outside_unit_cost": 12.25}
    r = superclient.post(W, json=body)
    assert r.status_code == 201, r.text
    wc_id = r.json()["id"]

    def option():
        rows = superclient.get(f"{B}/bom-structures/work-centers").json()
        w = next(w for w in rows if w["id"] == wc_id)
        return tuple(w[f"default_{k}"] for k in ("setup_minutes", "move_minutes", "workers", "outside_unit_cost"))

    assert option() == (15.0, 7.5, 3, 12.25)
    # they are optional: cleared ones fill nothing
    r = superclient.put(f"{W}/{wc_id}", json={"default_setup_minutes": None, "default_workers": 2})
    assert r.status_code == 200, r.text
    assert option() == (None, 7.5, 2, 12.25)
    for bad in ({"default_workers": 0}, {"default_setup_minutes": -1}, {"default_move_minutes": 1.234},
                {"default_outside_unit_cost": -1}):
        assert superclient.put(f"{W}/{wc_id}", json=bad).status_code == 422


# ── item prices (preferred supplier) and the printed BOM ──
def _supply(db, make_supplier, item, price, **kw):
    from app.modules.materials.models import MaterialSupplier

    supplier = make_supplier()
    db.add(MaterialSupplier(material_id=item.id, supplier_id=supplier.id, cost_price=price, **kw))
    db.flush()
    return supplier


def test_items_show_the_preferred_suppliers_price(db, superclient, api, make_user, make_supplier, make_product, make_item):
    p, sub = make_product(), make_product()
    fabric, tag, made, thread = make_item(), make_item(), make_item(), make_item()
    sub.material_id = made.id
    _detail(db, p, fabric, tag, made)
    _detail(db, sub, thread)
    _supply(db, make_supplier, fabric, 90)  # cheaper, but not the preferred one
    best = _supply(db, make_supplier, fabric, 120.5, is_preferred=True)
    _supply(db, make_supplier, tag, 5, is_preferred=True, active=False)
    _supply(db, make_supplier, thread, 7, is_preferred=True)
    assert _save(superclient, sub, [_step("Sub", _mat(thread, 2))]).status_code == 200
    r = _save(superclient, p, [_step("Root", _mat(fabric, 2), _mat(tag), _mat(made))])
    assert r.status_code == 200, r.text
    for body in (r.json(), superclient.get(_url(p)).json()):
        a, b, c = body["steps"][0]["materials"]
        assert (a["unit_price"], a["price_supplier_name"]) == (120.5, best.company_name)
        assert b["unit_price"] is None  # its preferred supplier link is inactive
        assert c["sub_structure"]["steps"][0]["materials"][0]["unit_price"] == 7
    options = {o["id"]: o for o in superclient.get(f"{B}/design-brief/item-options").json()}
    assert options[fabric.id]["unit_price"] == 120.5

    viewer = api(make_user(permissions=[("products", "view")])[1])  # no cost_price permission
    assert viewer.get(_url(p)).json()["steps"][0]["materials"][0]["unit_price"] is None
    assert all(o["unit_price"] is None for o in viewer.get(f"{B}/design-brief/item-options").json())


def test_print_the_approved_bom_without_prices(db, superclient, api, make_user, make_supplier, make_product, make_item):
    p, carton, tag = make_product(), make_item(), make_item()
    _detail(db, p, carton, tag)
    _supply(db, make_supplier, tag, 4321.99, is_preferred=True)
    s = _save(superclient, p, [
        _step("Packing", _mat(carton), instructions="Seal both ends"),
        _step("Cutting", _mat(tag, 3, scrap_pct=5), quantity=2, minutes_per_unit=0.5),
    ]).json()
    doc = f"/api/v1/reporting/documents/bom-structure/{s['id']}"
    assert superclient.get(doc).status_code == 400  # one waiting for approval is not for the factory
    _approved(superclient, p)
    r = superclient.get(doc)
    assert r.status_code == 200, r.text
    html = r.text
    for text in ("BILL OF MATERIALS", p.item_code, p.name, "Packing", "Cutting", tag.item_code, "1.2.1", "Seal both ends",
                 "0.5 min", "5%"):
        assert text in html, text
    assert "4,321.99" not in html and "4321.99" not in html
    ops = html[html.index("Operations (in working order)"):]
    assert ops.index("Cutting") < ops.index("Packing")
    row = html[html.index(tag.item_code):]
    assert "6" in row[:row.index("</tr>")]  # 3 per BOM x 2 BOMs per product
    assert api(make_user(permissions=[])[1]).get(doc).status_code == 403
