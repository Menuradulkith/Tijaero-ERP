"""Customers: validation, uniqueness, credit-balance integrity, paging, export, contact persons."""
import uuid

import pytest

C = "/api/v1/customers"


def _u() -> str:
    return uuid.uuid4().hex[:8]


def _body(**kw):
    u = _u()
    b = {"customer_type": "individual", "customer_name": f"QA Cust {u}", "title": "Mr", "gender": "m", "civil_status": "single",
         "no_of_kids": "0", "mobile_contact_number": "+94771234567", "email": f"qa.{u}@example.com", "customer_category": "customer", "tax_area": "domestic_standard", "accounting_group": "local_trade", "vat_registration_number": "VAT-QA-1",
         "bank_account_name": "QA", "bank_name": "QA Bank", "bank_account_no": "123456", "credit_days": 30, "max_credit_limit": 1000}
    b.update(kw)
    return b


def _business(**kw):
    u = _u()
    return _body(customer_type="business", company_name=f"QA Co {u}", customer_name=f"QA Co {u}", title=None, gender=None,
                 civil_status=None, no_of_kids=None, **kw)


def _addr(**kw):
    return {"address_type": "billing", "address_line1": "1 Main St", "city": "Colombo", **kw}


@pytest.fixture
def customer(superclient):
    r = superclient.post(f"{C}/", json=_body())
    assert r.status_code == 201, r.text
    return r.json()


class TestCreateValidation:
    @pytest.mark.parametrize("field,value", [
        ("customer_name", "   "), ("customer_name", "N" * 256), ("email", "nope"), ("email", "a" * 70 + "@x.com"),
        ("credit_days", -1), ("credit_days", 2 ** 40), ("max_credit_limit", -1), ("max_credit_limit", 2 ** 40), ("max_credit_limit", 10.5),
        ("birthdate", "2999-01-01"), ("birthdate", "1800-01-01"), ("birthdate", "2026-02-30"),
        ("id_card_number", "1" * 13), ("id_card_number", "<b>"), ("passport_no", "P" * 51),
        ("gender", "alien"), ("civil_status", "x" * 31), ("civil_status", "complicated"), ("no_of_kids", "lots"), ("no_of_kids", "-3"),
        ("country_id", 2 ** 40), ("country_id", 0), ("agent_user_id", 2 ** 40), ("agent_user_id", 0),
        ("addresses", [_addr(city="C" * 121)]), ("addresses", [_addr(postal_code="1" * 21)]), ("addresses", [_addr(address_line1="A" * 1001)]),
        ("addresses", [_addr(address_type="home")]), ("addresses", [_addr(), _addr()]), ("addresses", [_addr(is_primary=True), _addr(address_type="shipping", is_primary=True)]),
        ("extra_contact_numbers", ["abc"]), ("extra_contact_numbers", ["0771234567"]), ("extra_contact_numbers", ["0711111111", "+94711111111"]), ("extra_contact_numbers", [f"+9471{n:07d}" for n in range(21)]),
        ("contact_person_email", "x"), ("contact_person_phone", "abc"), ("contact_person_designation", "Buyer"), ("incoterm", "DAT"), ("shipment_method", "road"),
        ("shipping_agent", {"name": " "}), ("shipping_agent", {"name": "A", "email": "x"}), ("shipping_agent", {"name": "A", "phone": "abc"}),
        ("bank_name", "B" * 256), ("bank_account_no", "9" * 51), ("customer_type", "alien"),
        ("title", "King"), ("title", "<b>Mr</b>"), ("bank_swift_code", "!!"), ("bank_swift_code", "ABC123"),
    ])
    def test_rejected(self, superclient, field, value):
        r = superclient.post(f"{C}/", json=_body(**{field: value}))
        assert r.status_code == 422, (field, value, r.text[:200])

    @pytest.mark.parametrize("value,stored", [("Mr", "mr"), ("MRS", "mrs"), ("miss", "miss"), ("Dr.", "dr")])
    def test_title_is_normalised(self, superclient, value, stored):
        r = superclient.post(f"{C}/", json=_body(title=value))
        assert r.status_code == 201, r.text
        assert r.json()["title"] == stored

    @pytest.mark.parametrize("value,stored", [("boclklx1", "BOCLKLX1"), (" HBLI LKLX XXX ", "HBLILKLXXXX"), ("", None)])
    def test_swift_is_normalised(self, superclient, value, stored):
        r = superclient.post(f"{C}/", json=_body(bank_swift_code=value))
        assert r.status_code == 201, r.text
        assert r.json()["bank_swift_code"] == stored

    def test_unknown_country_and_currency_are_400(self, superclient):
        assert superclient.post(f"{C}/", json=_body(country_id=99999999)).status_code == 400
        assert superclient.post(f"{C}/", json=_body(addresses=[_addr(country_id=99999999)])).status_code == 400
        assert superclient.post(f"{C}/", json=_body(default_currency="ZZZ")).status_code == 400

    def test_trim_and_blank_optionals(self, superclient):
        r = superclient.post(f"{C}/", json=_body(customer_name=f"  Trim {_u()} ", occupation="", birthdate="", addresses=[_addr(city="  ")]))
        assert r.status_code == 201, r.text
        j = r.json()
        assert j["customer_name"] == j["customer_name"].strip() and j["occupation"] is None and j["birthdate"] is None and j["addresses"][0]["city"] is None

    def test_business_requires_company(self, superclient):
        b = _business()
        b["company_name"] = ""
        assert superclient.post(f"{C}/", json=b).status_code == 422

    def test_local_domain_email_is_accepted(self, superclient):
        assert superclient.post(f"{C}/", json=_body(email=f"x{_u()}@tijaero.local")).status_code == 201


class TestCreditBalancesAreServerControlled:
    def test_client_cannot_set_left_or_initial_credit(self, superclient):
        r = superclient.post(f"{C}/", json=_body(max_credit_limit=1000, left_credit_amount=999999, initial_credit_amount=999999))
        assert r.status_code == 201
        assert r.json()["left_credit_amount"] == 1000 and r.json()["initial_credit_amount"] == 1000

    def test_update_ignores_client_balances_and_recomputes_on_limit_change(self, superclient, customer):
        cid = customer["id"]
        r = superclient.put(f"{C}/{cid}", json={"left_credit_amount": 5000, "initial_credit_amount": 5000})
        assert r.status_code == 200 and r.json()["left_credit_amount"] == customer["left_credit_amount"]
        r = superclient.put(f"{C}/{cid}", json={"max_credit_limit": 2500})
        assert r.json()["max_credit_limit"] == 2500 and r.json()["initial_credit_amount"] == 2500 and r.json()["left_credit_amount"] == 2500


class TestUniqueness:
    def test_email_is_unique_ignoring_case_and_spaces(self, superclient, customer):
        for variant in (customer["email"].upper(), f" {customer['email']} "):
            assert superclient.post(f"{C}/", json=_body(email=variant)).status_code == 409

    def test_other_identifiers_unique(self, superclient):
        n = _u()
        assert superclient.post(f"{C}/", json=_body(id_card_number=f"NIC{n}")).status_code == 201
        assert superclient.post(f"{C}/", json=_body(id_card_number=f"nic{n}")).status_code == 409
        assert superclient.post(f"{C}/", json=_body(passport_no=f"PP{n}")).status_code == 201
        assert superclient.post(f"{C}/", json=_body(passport_no=f"pp{n}")).status_code == 409
        assert superclient.post(f"{C}/", json=_business(company_registration_number=f"REG{n}")).status_code == 201
        assert superclient.post(f"{C}/", json=_business(company_registration_number=f" reg{n} ")).status_code == 409
        assert superclient.post(f"{C}/", json=_business(tax_registration_number=f"TAX{n}")).status_code == 201
        assert superclient.post(f"{C}/", json=_business(tax_registration_number=f"tax{n}")).status_code == 409

    def test_names_and_phones_may_repeat(self, superclient, customer):
        assert superclient.post(f"{C}/", json=_body(customer_name=customer["customer_name"])).status_code == 201
        assert superclient.post(f"{C}/", json=_body(mobile_contact_number=customer["mobile_contact_number"])).status_code == 201

    def test_update_to_a_taken_email_is_409_and_own_email_is_fine(self, superclient, customer):
        other = superclient.post(f"{C}/", json=_body()).json()
        assert superclient.put(f"{C}/{other['id']}", json={"email": customer["email"].upper()}).status_code == 409
        assert superclient.put(f"{C}/{customer['id']}", json={"email": customer["email"]}).status_code == 200

    def test_database_index_backs_the_rule(self, db):
        from sqlalchemy.exc import IntegrityError

        from app.core import timezone as tz
        from app.modules.customers.models import Customer

        def row(email):
            return Customer(customer_no=_u()[:8], customer_name="X", email=email, credit_days=0, max_credit_limit=0, active=True,
                            date_joined=tz.now(), customer_type="individual")

        e = f"dup{_u()}@example.com"
        db.add(row(e))
        db.flush()
        with pytest.raises(IntegrityError):
            with db.begin_nested():
                db.add(row(f" {e.upper()} "))
                db.flush()


class TestUpdateRules:
    @pytest.mark.parametrize("body", [
        {"customer_name": None}, {"customer_name": "  "}, {"customer_name": "N" * 256}, {"email": "x"}, {"credit_days": -1},
        {"max_credit_limit": -1}, {"max_credit_limit": 2 ** 40}, {"active": None}, {"birthdate": "2999-01-01"}, {"country_id": 2 ** 40},
    ])
    def test_rejected(self, superclient, customer, body):
        assert superclient.put(f"{C}/{customer['id']}", json=body).status_code == 422

    def test_cannot_clear_required_data_or_become_business_without_company(self, superclient, customer):
        assert superclient.put(f"{C}/{customer['id']}", json={"mobile_contact_number": ""}).status_code == 422
        assert superclient.put(f"{C}/{customer['id']}", json={"customer_type": "business"}).status_code == 422

    def test_ids_are_bounded(self, superclient):
        assert superclient.get(f"{C}/{2 ** 31}").status_code == 422
        assert superclient.put(f"{C}/{2 ** 40}", json={}).status_code == 422

    def test_stale_version_is_409(self, superclient, customer):
        cid = customer["id"]
        assert superclient.put(f"{C}/{cid}", json={"occupation": "a", "expected_version": customer["version"]}).status_code == 200
        r = superclient.put(f"{C}/{cid}", json={"occupation": "b", "expected_version": customer["version"]})
        assert r.status_code == 409


class TestListPagingExport:
    def test_list_is_ordered_and_search_literal(self, superclient, customer):
        ids = [c["id"] for c in superclient.get(f"{C}/", params={"limit": 100000}).json()]
        assert ids == sorted(ids, reverse=True)  # newest first
        assert superclient.get(f"{C}/search", params={"q": "%"}).json() == []

    def test_paged(self, superclient):
        tag = _u()
        for i in range(5):
            assert superclient.post(f"{C}/", json=_body(customer_name=f"PG {tag} {i}")).status_code == 201
        p = superclient.get(f"{C}/paged", params={"q": tag, "size": 2, "page": 0}).json()
        assert p["total"] == 5 and p["pages"] == 3 and len(p["items"]) == 2
        names = []
        for pg in range(3):
            names += [x["customer_name"] for x in superclient.get(f"{C}/paged", params={"q": tag, "size": 2, "page": pg}).json()["items"]]
        assert names == sorted(names, reverse=True) and len(set(names)) == 5  # default: newest first
        d = superclient.get(f"{C}/paged", params={"q": tag, "sort_by": "customer_name", "order": "desc", "size": 1}).json()
        assert d["items"][0]["customer_name"].endswith("4")
        assert superclient.get(f"{C}/paged", params={"q": tag, "active": "false"}).json()["total"] == 0
        assert superclient.get(f"{C}/paged", params={"size": 0}).status_code == 422
        assert superclient.get(f"{C}/paged", params={"sort_by": "x; drop table customers"}).status_code == 200

    def test_unfiltered_total_matches_list(self, superclient, customer):
        full = superclient.get(f"{C}/", params={"limit": 100000}).json()
        assert superclient.get(f"{C}/paged", params={"size": 1}).json()["total"] == len(full)

    def test_export_neutralises_formulas_and_labels_gender(self, superclient):
        n = _u()
        assert superclient.post(f"{C}/", json=_body(customer_name=f'=HYPERLINK("http://x","{n}")', gender="u")).status_code == 201
        ex = superclient.get(f"{C}/export-csv")
        assert ex.status_code == 200
        row = next(line for line in ex.text.splitlines() if n in line)
        assert "'=HYPERLINK" in row and '"=HYPERLINK' not in row
        assert ",Other," in row


class TestAddressesAndContacts:
    """One address per type, one of them primary; each has at most one contact person."""

    def cp(self, **kw):
        return {"title": "Mr", "full_name": f"Person {_u()}", "phone": "+94771234500", **kw}

    def save(self, client, customer, *addresses):
        return client.put(f"{C}/{customer['id']}", json={"addresses": list(addresses)})

    @pytest.mark.parametrize("body", [{"full_name": "  "}, {"full_name": "N" * 256}, {"title": " "}, {"email": "x"}, {"phone": "abc"},
                                      {"phone": ""}, {"designation": "d" * 256}])
    def test_bad_contact_is_rejected(self, superclient, customer, body):
        assert self.save(superclient, customer, _addr(contact=self.cp(**body))).status_code == 422

    def test_each_address_keeps_its_own_contact(self, superclient, customer):
        r = self.save(superclient, customer, _addr(contact=self.cp(full_name="Bill")),
                      _addr(address_type="warehouse", address_line1="Dock 4", contact=self.cp(full_name="Wes")))
        assert r.status_code == 200, r.text
        saved = {a["address_type"]: a for a in superclient.get(f"{C}/{customer['id']}").json()["addresses"]}
        assert {k: a["contact"]["full_name"] for k, a in saved.items()} == {"billing": "Bill", "warehouse": "Wes"}
        assert saved["warehouse"]["address_line1"] == "Dock 4"

    def test_a_contact_can_be_changed_and_removed(self, superclient, db, customer):
        from app.modules.customers.models import CustomerContactPerson

        self.save(superclient, customer, _addr(contact=self.cp(full_name="One")))
        (a,) = self.save(superclient, customer, _addr(contact=self.cp(full_name="Two"))).json()["addresses"]
        assert a["contact"]["full_name"] == "Two"
        (a,) = self.save(superclient, customer, _addr()).json()["addresses"]
        assert a["contact"] is None
        assert not db.query(CustomerContactPerson).filter(CustomerContactPerson.full_name.in_(["One", "Two"])).count()

    def primary(self, r):
        assert r.status_code == 200, r.text
        return [a["address_type"] for a in r.json()["addresses"] if a["is_primary"]]

    def test_there_is_always_exactly_one_primary_address(self, superclient, customer):
        ship, wh = _addr(address_type="shipping"), _addr(address_type="warehouse")
        assert self.primary(self.save(superclient, customer, ship)) == ["shipping"]  # the first one added
        assert self.primary(self.save(superclient, customer, _addr(), ship)) == ["shipping"]  # stays when none is chosen
        assert self.primary(self.save(superclient, customer, _addr(is_primary=True), ship)) == ["billing"]
        assert self.primary(self.save(superclient, customer, _addr(), ship, {**wh, "is_primary": True})) == ["warehouse"]
        assert self.primary(self.save(superclient, customer, {**ship, "is_primary": True}, wh)) == ["shipping"]
        assert self.primary(self.save(superclient, customer, wh, _addr())) == ["warehouse"]  # the primary one was removed

    def test_changing_the_type_of_the_primary_address(self, superclient, customer):
        (a,) = self.save(superclient, customer, _addr(contact=self.cp(full_name="Stay"))).json()["addresses"]
        r = self.save(superclient, customer, {**a, "address_type": "shipping"})
        assert self.primary(r) == ["shipping"]
        assert [x["contact"]["full_name"] for x in r.json()["addresses"]] == ["Stay"]

    def test_documents_fall_back_to_the_primary_address_and_general_contact(self, superclient, db, customer):
        from app.modules.customers.models import Customer
        from app.reporting.documents import customer_party

        superclient.put(f"{C}/{customer['id']}", json={"contact_person_name": "Gina", "contact_person_phone": "+94770000001", "addresses": [
            _addr(), _addr(address_type="warehouse", address_line1="Dock 4", is_primary=True)]})
        c = db.get(Customer, customer["id"])
        db.refresh(c)
        assert (c.billing_address.address_type, c.shipping_address.address_type) == ("billing", "warehouse")
        party = customer_party(c, "Ship to", shipping=True)
        assert (party["attention"], party["phone"], party["lines"][0]) == ("Gina", "+94770000001", "Dock 4")
        self.save(superclient, customer, _addr(address_type="shipping", contact=self.cp(full_name="Sue", phone="+94770000002")))
        db.refresh(c)
        party = customer_party(c, "Ship to", shipping=True)
        assert (party["attention"], party["phone"]) == ("Sue", "+94770000002")
        assert c.billing_address.address_type == "shipping"

    def test_other_edits_leave_the_addresses_alone(self, superclient, customer):
        self.save(superclient, customer, _addr(contact=self.cp()))
        (a,) = superclient.put(f"{C}/{customer['id']}", json={"occupation": "x"}).json()["addresses"]
        assert a["contact"] and a["is_primary"]


class TestContactInformation:
    """One primary number plus any number of extra ones, and an optional general contact person."""

    def test_extra_numbers_are_normalised_replaced_and_logged(self, superclient, customer):
        r = superclient.put(f"{C}/{customer['id']}", json={"extra_contact_numbers": ["071 111 1111", "", "+94712222222"]})
        assert r.status_code == 200 and r.json()["extra_contact_numbers"] == ["+94711111111", "+94712222222"], r.text
        assert r.json()["mobile_contact_number"] == customer["mobile_contact_number"]
        log = superclient.get("/api/v1/activity-history/", params={"entity_type": "customer", "entity_id": customer["id"]})
        if log.status_code == 200:
            assert "+94711111111, +94712222222" in log.text
        assert superclient.put(f"{C}/{customer['id']}", json={"mobile_contact_number": "0711111111"}).status_code == 422
        assert superclient.put(f"{C}/{customer['id']}", json={"extra_contact_numbers": None}).status_code == 422
        assert superclient.put(f"{C}/{customer['id']}", json={"extra_contact_numbers": []}).json()["extra_contact_numbers"] == []

    def test_general_contact_is_optional_but_needs_a_name(self, superclient, customer):
        assert customer["contact_person_name"] is None and "Basic Info" not in customer["missing_tabs"]
        url = f"{C}/{customer['id']}"
        assert superclient.put(url, json={"contact_person_phone": "0711111111"}).status_code == 422
        r = superclient.put(url, json={"contact_person_name": "Gina", "contact_person_phone": "0711111111", "contact_person_title": "Mrs"})
        assert r.status_code == 200 and r.json()["contact_person_phone"] == "+94711111111", r.text
        assert superclient.put(url, json={"contact_person_name": None}).status_code == 422
        assert superclient.put(url, json={f"contact_person_{f}": None for f in ("name", "phone", "title")}).status_code == 200


class TestShippingInfo:
    """Incoterm, shipment method and a shipping agent record shared by all customers."""

    def agent(self, **kw):
        return {"name": f"Agent {_u()}", "company": "QA Freight", "phone": "0112345678", "email": "ops@example.com", "address": "Port Rd", **kw}

    def test_saved_optional_and_clearable(self, superclient, customer):
        assert "Shipping Info" not in customer["missing_tabs"]
        url = f"{C}/{customer['id']}"
        c = superclient.put(url, json={"incoterm": "FOB", "shipment_method": "air"}).json()
        assert (c["incoterm"], c["shipment_method"]) == ("FOB", "air")
        c = superclient.put(url, json={"incoterm": None, "shipment_method": ""}).json()
        assert (c["incoterm"], c["shipment_method"]) == (None, None)

    def test_new_agent_can_be_picked_for_another_customer_without_a_copy(self, superclient, customer):
        new = self.agent()
        first = superclient.post(f"{C}/", json=_body(shipping_agent=new)).json()
        agent = first["shipping_agent"]
        assert agent["phone"] == "+94112345678" and not first["shipping_agent_shared"]
        assert [a["id"] for a in superclient.get(f"{C}/shipping-agents").json() if a["name"] == new["name"]] == [agent["id"]]
        # the same one again is refused, also in another case
        assert superclient.put(f"{C}/{customer['id']}", json={"shipping_agent": {**new, "name": new["name"].upper()}}).status_code == 409
        second = superclient.put(f"{C}/{customer['id']}", json={"shipping_agent_id": agent["id"]}).json()
        assert second["shipping_agent"] == agent and second["shipping_agent_shared"]
        # its details are now used by two customers: neither can change them
        r = superclient.put(f"{C}/{first['id']}", json={"shipping_agent": {**agent, "phone": "0110000000"}})
        assert r.status_code == 400 and "other customers" in r.json()["detail"], r.text
        assert superclient.put(f"{C}/{customer['id']}", json={"shipping_agent_id": None}).json()["shipping_agent"] is None
        fixed = superclient.put(f"{C}/{first['id']}", json={"shipping_agent": {**agent, "phone": "0110000000"}}).json()["shipping_agent"]
        assert (fixed["id"], fixed["phone"]) == (agent["id"], "+94110000000")

    def test_wrong_agents_are_refused(self, superclient, customer):
        other = superclient.post(f"{C}/", json=_body(shipping_agent=self.agent())).json()["shipping_agent"]
        url = f"{C}/{customer['id']}"
        assert superclient.put(url, json={"shipping_agent_id": 2_000_000_000}).status_code == 400
        assert superclient.put(url, json={"shipping_agent": {**other, "name": f"Other {_u()}"}}).status_code == 400
        assert superclient.put(url, json={"shipping_agent": self.agent(), "shipping_agent_id": other["id"]}).status_code == 422

    def test_agent_list_needs_customer_view(self, api, make_user):
        _, token = make_user(permissions=[("expenses", "view")])
        assert api(token).get(f"{C}/shipping-agents").status_code == 403


class TestAgent:
    """The agent of a customer is an active ERP user who can make quotations or sales orders."""

    def test_only_sales_users_can_be_picked(self, superclient, db, make_user):
        sales, _ = make_user(permissions=[("sales_orders", "create")])
        looker, _ = make_user(permissions=[("sales_orders", "view"), ("quotations", "view")])
        gone, _ = make_user(permissions=[("quotations", "create")])
        gone.is_active = False
        db.flush()
        ids = {u["id"] for u in superclient.get(f"{C}/agents").json()}
        assert sales.id in ids and not {looker.id, gone.id} & ids
        assert superclient.post(f"{C}/", json=_body(agent_user_id=looker.id)).status_code == 400
        c = superclient.post(f"{C}/", json=_body(agent_user_id=sales.id)).json()
        assert c["agent_user_id"] == sales.id and c["agent_name"]
        found = superclient.get(f"{C}/paged", params={"agent_user_id": sales.id}).json()
        assert [x["id"] for x in found["items"]] == [c["id"]]

    def test_a_former_sales_user_stays_until_changed(self, superclient, db, make_user):
        sales, _ = make_user(permissions=[("quotations", "create")])
        c = superclient.post(f"{C}/", json=_body(agent_user_id=sales.id)).json()
        sales.is_active = False
        db.flush()
        r = superclient.put(f"{C}/{c['id']}", json={"occupation": "x", "agent_user_id": sales.id})
        assert r.status_code == 200, r.text
        assert superclient.put(f"{C}/{c['id']}", json={"agent_user_id": None}).json()["agent_user_id"] is None

    def test_agent_commissions_are_gone(self, superclient):
        paths = superclient.get("/api/v1/openapi.json").json()["paths"]
        assert not [p for p in paths if "commission" in p and "/hr/sales-commissions" not in p]


class TestCorrespondentBank:
    """Banking Details > Correspondent Bank Info: name, location, SWIFT, IBAN."""

    def test_saved_and_normalised(self, superclient):
        r = superclient.post("/api/v1/customers/", json=_body(
            correspondent_bank_name="Bank of America", correspondent_bank_location="New York, USA",
            correspondent_bank_swift_code="bofaus3n", correspondent_bank_iban="gb29 nwbk 6016 1331 9268 19",
        ))
        assert r.status_code == 201, r.text
        c = r.json()
        assert c["correspondent_bank_swift_code"] == "BOFAUS3N"
        assert c["correspondent_bank_iban"] == "GB29NWBK60161331926819"
        assert c["correspondent_bank_location"] == "New York, USA"

    @pytest.mark.parametrize("field,value", [("correspondent_bank_swift_code", "BAD"), ("correspondent_bank_iban", "12345")])
    def test_bad_format_rejected(self, superclient, field, value):
        assert superclient.post("/api/v1/customers/", json=_body(**{field: value})).status_code == 422


class TestTaxAndCategory:
    """Category is mandatory on create; the tax and accounting fields are on the Payment tab, which can be filled in later."""

    def test_category_is_mandatory_on_create(self, superclient):
        body = _body()
        body.pop("customer_category")
        assert superclient.post(f"{C}/", json=body).status_code == 422

    @pytest.mark.parametrize("field", ["tax_area", "accounting_group", "vat_registration_number"])
    def test_payment_tab_is_incomplete_without_it(self, superclient, field):
        body = _body()
        value = body.pop(field)
        r = superclient.post(f"{C}/", json=body)
        assert r.status_code == 201, r.text
        c = r.json()
        assert "Payment" in c["missing_tabs"]
        r = superclient.put(f"{C}/{c['id']}", json={field: value})
        assert r.status_code == 200 and "Payment" not in r.json()["missing_tabs"], r.text

    @pytest.mark.parametrize("field", ["tax_area", "accounting_group", "vat_registration_number", "customer_category"])
    def test_cannot_be_cleared(self, superclient, customer, field):
        assert superclient.put(f"{C}/{customer['id']}", json={field: None}).status_code == 422

    def test_saved(self, superclient):
        r = superclient.post(f"{C}/", json=_body(customer_category="prospect", tax_area="export",
                                                 accounting_group="foreign_trade", tax_registration_number="TIN-9"))
        assert r.status_code == 201, r.text
        c = r.json()
        assert (c["customer_category"], c["tax_area"], c["accounting_group"], c["tax_registration_number"]) == (
            "prospect", "export", "foreign_trade", "TIN-9")

    @pytest.mark.parametrize("field,value", [("customer_category", "vip"), ("tax_area", "mars"), ("accounting_group", "x")])
    def test_bad_values_rejected(self, superclient, field, value):
        assert superclient.post(f"{C}/", json=_body(**{field: value})).status_code == 422
