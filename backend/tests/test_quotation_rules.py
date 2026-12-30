"""Quotations: validation, created -> sent -> confirmed / rejected (no approval), branch scope, listing."""
from datetime import date, timedelta

import pytest

from tests.conftest import allow_orders

Q = "/api/v1/sales/quotes"


def _item(world, **kw):
    return {"product_id": world["product"].id, "quantity": 2, "selling_price": 100, "minimum_selling_price": 80, "warrenty_month": "12", **kw}


def _body(world, branch=None, **kw):
    b = {
        "branch_code": (branch or world["branch"]).branch_code, "customer_id": world["customer"].id,
        "valid_until": (date.today() + timedelta(days=14)).isoformat(), "items": [_item(world)],
    }
    b.update(kw)
    return b


@pytest.fixture
def world(make_branch, make_customer, make_product):
    return {"branch": make_branch(), "other": make_branch(), "customer": make_customer(), "product": make_product()}


@pytest.fixture
def quote(superclient, world):
    r = superclient.post(f"{Q}/", json=_body(world))
    assert r.status_code == 201, r.text
    return r.json()


class TestCreateValidation:
    @pytest.mark.parametrize("patch", [
        {"items": []}, {"valid_until": "2000-01-01"}, {"valid_until": "2999-01-01"}, {"valid_until": "2026-02-30"},
        {"expected_delivery_date": "2000-01-01"}, {"tax_mode": "weird"}, {"tax_rate": 101},
        {"discount_type": "percentage", "discount_value": 150}, {"discount_value": "NaN"}, {"discount_type": "fixed", "discount_value": -1},
        {"remarks": "R" * 2001}, {"terms_conditions": "T" * 5001}, {"customer_notes": "N" * 2001},
        {"customer_id": 2 ** 40}, {"customer_id": 0}, {"sale_rep_id": 2 ** 40}, {"branch_code": " "},
        {"branch_code": "B" * 201}, {"quote_type": "invoice"},
    ])
    def test_header_rejected(self, superclient, world, patch):
        r = superclient.post(f"{Q}/", json=_body(world, **patch))
        assert r.status_code == 422, (patch, r.text[:200])

    @pytest.mark.parametrize("patch", [
        {"quantity": 0}, {"quantity": -1}, {"quantity": 2 ** 40}, {"selling_price": 0}, {"selling_price": -1}, {"selling_price": 1e30},
        {"selling_price": "NaN"}, {"selling_price": 50, "minimum_selling_price": 80}, {"warrenty_month": "forever"}, {"warrenty_month": "9" * 10000},
        {"remark": "r" * 501}, {"description": "d" * 1001}, {"discount_percent": 101}, {"product_id": 2 ** 40}, {"product_id": 0},
        {"price_tier_id": 2 ** 40}, {"min_price": 10, "max_price": 5},
    ])
    def test_line_rejected(self, superclient, world, patch):
        r = superclient.post(f"{Q}/", json=_body(world, items=[_item(world, **patch)]))
        assert r.status_code == 422, (patch, r.text[:200])

    def test_fixed_discount_is_bounded(self, superclient, world):
        r = superclient.post(f"{Q}/", json=_body(world, discount_type="fixed", discount_value=1e8))
        assert r.status_code == 400

    def test_valid_create_records_the_creator_and_ignores_mass_assignment(self, superclient, superuser, world):
        r = superclient.post(f"{Q}/", json=_body(world, status="approved", approval=True, quote_no="HACK", total_amount=1, created_by=99))
        assert r.status_code == 201, r.text
        j = r.json()
        assert j["status"] == "created" and j["approval"] is False and j["quote_no"] != "HACK" and j["total_amount"] == 200
        assert j["version"]
        assert superclient.get(f"{Q}/{j['id']}").json()["created_by_name"]

    def test_unknown_references(self, superclient, world):
        assert superclient.post(f"{Q}/", json=_body(world, customer_id=99999999)).status_code == 404
        assert superclient.post(f"{Q}/", json=_body(world, branch_code="NO-SUCH")).status_code in (400, 404)


class TestUpdateRules:
    @pytest.mark.parametrize("patch", [
        {"items": []}, {"branch_code": None}, {"customer_id": None}, {"valid_until": "2000-01-01"}, {"remarks": "R" * 2001},
        {"discount_type": "percentage", "discount_value": 150}, {"items": [_item({"product": type("P", (), {"id": 1})()}, quantity=-1)]},
    ])
    def test_rejected(self, superclient, quote, patch):
        assert superclient.put(f"{Q}/{quote['id']}", json=patch).status_code == 422

    def test_unknown_branch_is_refused_not_stored(self, superclient, quote):
        assert superclient.put(f"{Q}/{quote['id']}", json={"branch_code": "NO-SUCH"}).status_code in (400, 404)
        assert superclient.get(f"{Q}/{quote['id']}").json()["branch_code"] == quote["branch_code"]

    def test_stale_version_is_409(self, superclient, quote):
        assert superclient.put(f"{Q}/{quote['id']}", json={"remarks": "a", "expected_version": quote["version"]}).status_code == 200
        assert superclient.put(f"{Q}/{quote['id']}", json={"remarks": "b", "expected_version": quote["version"]}).status_code == 409

    def test_ids_are_bounded(self, superclient):
        assert superclient.get(f"{Q}/{2 ** 31}").status_code == 422
        assert superclient.put(f"{Q}/{2 ** 40}", json={}).status_code == 422
        assert superclient.patch(f"{Q}/{2 ** 40}/status", json={"status": "expired"}).status_code == 422
        assert superclient.get(f"{Q}/0").status_code == 422


class TestStatusRules:
    @pytest.fixture
    def manager(self, make_user, world):
        return make_user(permissions=[("quotations", "view"), ("quotations", "create"), ("quotations", "update"), ("quotations", "delete")], branches=[world["branch"]])

    def test_status_patch_cannot_approve_or_complete(self, superclient, api, manager, world):
        _u, token = manager
        c = api(token)
        mine = c.post(f"{Q}/", json=_body(world)).json()
        for target in ("approved", "completed", "rejected", "pending_approval", "so_created", "partially_processed", "sent", "confirmed", "created"):
            assert c.patch(f"{Q}/{mine['id']}/status", json={"status": target}).status_code == 400, target
        assert c.post(f"{Q}/{mine['id']}/accept").status_code == 400
        for gone in ("bogus", "draft", "cancelled", "revised"):
            assert c.patch(f"{Q}/{mine['id']}/status", json={"status": gone}).status_code == 422, gone
        got = c.get(f"{Q}/{mine['id']}").json()
        assert got["status"] == "created" and got["approval"] is False

    def test_customer_facing_actions_need_a_sent_quote(self, superclient, quote):
        qid = quote["id"]
        for path in ("accept", "customer-approve", "under-review"):
            assert superclient.post(f"{Q}/{qid}/{path}", json={}).status_code == 400, path
        assert superclient.get(f"{Q}/{qid}").json()["status"] == "created"

    def test_sending_needs_no_approval_and_opens_the_flow(self, superclient, quote):
        qid = quote["id"]
        r = superclient.post(f"{Q}/{qid}/send")
        assert r.status_code == 200, r.text
        got = superclient.get(f"{Q}/{qid}").json()
        assert got["status"] == "sent" and got["submitted_date"] and got["approval_id"] is None
        assert superclient.post(f"{Q}/{qid}/send").status_code == 400
        assert superclient.post(f"{Q}/{qid}/confirm").status_code == 200

    def test_sent_quote_must_be_confirmed_and_rejection_needs_a_reason(self, superclient, quote):
        qid = quote["id"]
        # not sent yet: nothing to confirm
        assert superclient.post(f"{Q}/{qid}/confirm").status_code == 400
        assert superclient.post(f"{Q}/{qid}/send").status_code == 200
        # rejecting needs a reason
        assert superclient.post(f"{Q}/{qid}/reject-quote", json={}).status_code == 422
        assert superclient.post(f"{Q}/{qid}/reject-quote", json={"reason": "   "}).status_code in (400, 422)
        # confirm once
        r = superclient.post(f"{Q}/{qid}/confirm")
        assert r.status_code == 200 and r.json()["confirmed_date"] and r.json()["status"] == "confirmed"
        assert superclient.post(f"{Q}/{qid}/confirm").status_code == 400

    def test_sent_quote_can_be_rejected_with_a_reason(self, superclient, quote):
        qid = quote["id"]
        assert superclient.post(f"{Q}/{qid}/send").status_code == 200
        r = superclient.post(f"{Q}/{qid}/reject-quote", json={"reason": "Too expensive"})
        assert r.status_code == 200 and r.json()["status"] == "rejected" and r.json()["rejection_reason"] == "Too expensive"
        assert superclient.post(f"{Q}/{qid}/confirm").status_code == 400

    def test_there_is_no_cancel_or_revise(self, superclient, quote):
        for path in ("cancel", "revise"):  # reject it, or clone it into a new one
            assert superclient.post(f"{Q}/{quote['id']}/{path}", json={}, params={"reason": "x"}).status_code == 404

    def test_edited_until_it_is_sent_and_never_after(self, superclient, quote):
        url = f"{Q}/{quote['id']}"
        assert superclient.put(url, json={"remarks": "a"}).json()["status"] == "created"
        assert superclient.post(f"{url}/send").status_code == 200
        r = superclient.put(url, json={"remarks": "b"})
        assert r.status_code == 400 and "not sent yet can be edited" in r.json()["detail"], r.text
        assert superclient.get(url).json()["remarks"] == "a"

    def test_quotations_cannot_be_deleted(self, superclient, quote):
        assert superclient.delete(f"{Q}/{quote['id']}").status_code == 405
        assert superclient.get(f"{Q}/{quote['id']}").status_code == 200

    def test_an_unsent_quote_cannot_be_rejected(self, superclient, quote):
        assert superclient.post(f"{Q}/{quote['id']}/reject-quote", json={"reason": "x"}).status_code == 400


class TestBranchScope:
    @pytest.fixture
    def officer(self, make_user, world):
        return make_user(permissions=[("quotations", "view"), ("quotations", "create"), ("quotations", "update"), ("quotations", "delete")], branches=[world["branch"]])

    def test_other_branch_quotes_are_off_limits(self, superclient, api, officer, world):
        other = superclient.post(f"{Q}/", json=_body(world, world["other"])).json()
        _u, token = officer
        c = api(token)
        oid = other["id"]
        assert c.get(f"{Q}/{oid}").status_code == 403
        assert c.put(f"{Q}/{oid}", json={"remarks": "idor"}).status_code == 403
        for path in ("send", "confirm"):
            assert c.post(f"{Q}/{oid}/{path}").status_code == 403, path
        assert c.post(f"{Q}/{oid}/reject-quote", json={"reason": "idor"}).status_code == 403
        assert c.patch(f"{Q}/{oid}/status", json={"status": "expired"}).status_code == 403
        assert c.get(f"{Q}/{oid}/stock-availability").status_code == 403
        assert c.post(f"{Q}/", json=_body(world, world["other"])).status_code == 403
        assert c.get(f"{Q}/", params={"branch_code": world["other"].branch_code}).status_code == 403
        rows = c.get(f"{Q}/", params={"per_page": 200}).json()["items"]
        assert all(r["branch_code"] == world["branch"].branch_code for r in rows)
        assert c.get(f"{Q}/{oid}").json()["detail"].startswith("Access denied")

    def test_own_branch_works_and_cannot_move_elsewhere(self, api, officer, world):
        _u, token = officer
        c = api(token)
        mine = c.post(f"{Q}/", json=_body(world))
        assert mine.status_code == 201, mine.text
        assert c.get(f"{Q}/{mine.json()['id']}").status_code == 200
        assert c.put(f"{Q}/{mine.json()['id']}", json={"branch_code": world["other"].branch_code}).status_code == 403
        assert c.put(f"{Q}/{mine.json()['id']}", json={"remarks": "mine"}).status_code == 200


class TestListing:
    def test_total_is_the_real_count_and_search_is_literal(self, superclient, quote):
        full = superclient.get(f"{Q}/", params={"per_page": 200}).json()
        assert full["total"] == len(full["items"]) or full["total"] > len(full["items"])
        assert superclient.get(f"{Q}/", params={"per_page": 1}).json()["total"] == full["total"] >= 1
        assert superclient.get(f"{Q}/", params={"search": "%"}).json()["total"] == 0
        assert superclient.get(f"{Q}/", params={"search": quote["quote_no"]}).json()["total"] == 1

    def test_search_by_customer_name_sort_and_bounds(self, superclient, world, quote):
        name = world["customer"].customer_name
        assert superclient.get(f"{Q}/", params={"search": name}).json()["total"] >= 1
        d = superclient.get(f"{Q}/", params={"sort_by": "quote_no", "order": "asc", "per_page": 200}).json()["items"]
        nos = [x["quote_no"] for x in d]
        assert nos == sorted(nos)
        assert superclient.get(f"{Q}/", params={"sort_by": "x; drop table sales_quotes"}).status_code == 200
        for params in ({"per_page": 201}, {"per_page": 0}, {"page": 0}, {"customer_id": 2 ** 40}, {"status": "bogus"}, {"search": "a" * 300}):
            assert superclient.get(f"{Q}/", params=params).status_code == 422, params
        assert superclient.get(f"{Q}/expiring", params={"days": 10 ** 9}).status_code == 422


class TestTerms:
    TERMS = {"payment_term_days": 45, "shipment_method": "air", "expected_delivery_date": (date.today() + timedelta(days=30)).isoformat()}

    def test_saved_edited_and_cleared(self, superclient, world):
        q = superclient.post(f"{Q}/", json=_body(world, **self.TERMS)).json()
        assert {k: q[k] for k in self.TERMS} == self.TERMS
        r = superclient.put(f"{Q}/{q['id']}", json={"payment_term_days": 0, "shipment_method": "sea"})
        assert r.status_code == 200, r.text
        assert (r.json()["payment_term_days"], r.json()["shipment_method"]) == (0, "sea")
        r = superclient.put(f"{Q}/{q['id']}", json=dict.fromkeys(self.TERMS))
        assert all(r.json()[k] is None for k in self.TERMS)

    def test_printed(self, superclient, world):
        q = superclient.post(f"{Q}/", json=_body(world, **self.TERMS)).json()
        html = superclient.get(f"/api/v1/reporting/documents/quotation/{q['id']}").text
        assert all(t in html for t in ("Expiry date", "Requested delivery", "Net 45", "Air Freight"))

    @pytest.mark.parametrize("patch", [{"payment_term_days": -1}, {"payment_term_days": 3651}, {"shipment_method": "road"}])
    def test_invalid(self, superclient, world, patch):
        assert superclient.post(f"{Q}/", json=_body(world, **patch)).status_code == 422


class TestExpiry:
    @staticmethod
    def _pass_expiry(db, qid):
        from app.modules.sales.quotation_models import SalesQuote
        db.query(SalesQuote).filter(SalesQuote.id == qid).update({"valid_until": date.today() - timedelta(days=1)})
        db.commit()

    def test_not_on_the_expiry_date_itself(self, superclient, world):
        q = superclient.post(f"{Q}/", json=_body(world, valid_until=date.today().isoformat())).json()
        assert superclient.get(f"{Q}/{q['id']}").json()["status"] == "created"

    def test_an_unsent_quote_expires_for_good(self, superclient, db, quote):
        qid = quote["id"]
        self._pass_expiry(db, qid)
        rows = superclient.get(f"{Q}/", params={"search": quote["quote_no"], "status": "expired"}).json()["items"]
        assert [r["id"] for r in rows] == [qid]
        for patch in ({"remarks": "x"}, {"valid_until": (date.today() + timedelta(days=7)).isoformat()}):
            r = superclient.put(f"{Q}/{qid}", json=patch)  # clone it instead
            assert r.status_code == 400 and "expired" in r.json()["detail"], r.text
        assert superclient.get(f"{Q}/{qid}").json()["status"] == "expired"

    def test_cannot_be_sent_after_expiry(self, superclient, db, quote):
        self._pass_expiry(db, quote["id"])
        assert superclient.post(f"{Q}/{quote['id']}/send").status_code == 400
        assert superclient.get(f"{Q}/{quote['id']}").json()["status"] == "expired"

    def test_an_expired_quote_can_no_longer_be_sent_confirmed_or_ordered(self, superclient, db, superuser, world, quote):
        qid = quote["id"]
        assert superclient.post(f"{Q}/{qid}/send").status_code == 200
        allow_orders(qid)  # even an older quotation, which orders can be made from
        self._pass_expiry(db, qid)
        assert superclient.post(f"{Q}/{qid}/confirm").status_code == 400
        assert superclient.post(f"{Q}/{qid}/send").status_code == 400
        assert superclient.post(f"{Q}/{qid}/partial-so", json={"items": [{"item_id": quote["items"][0]["id"], "quantity": 1}]}).status_code == 400
        order = {"branch_code": world["branch"].branch_code, "customer_id": world["customer"].id, "sale_rep_id": superuser[0].id,
                 "payment_method": "cash", "cash_amount": 100, "source_quote_id": qid,
                 "items": [{"product_id": world["product"].id, "quantity": 1, "selling_price": 100, "minimum_selling_price": 80, "warrenty_month": "12"}]}
        r = superclient.post("/api/v1/sales/", json=order)
        assert r.status_code == 400 and "expired" in r.text, r.text

    def test_a_confirmed_quote_does_not_expire(self, superclient, db, quote):
        qid = quote["id"]
        assert superclient.post(f"{Q}/{qid}/send").status_code == 200
        assert superclient.post(f"{Q}/{qid}/confirm").status_code == 200
        self._pass_expiry(db, qid)
        superclient.get(f"{Q}/")
        assert superclient.get(f"{Q}/{qid}").json()["status"] == "confirmed"
