"""Finance races, duplicates and access rules found on 2026-12-29 (each was reproduced against a live server first).

The harness shares one connection, so real concurrency was proven live; here the rules, the database
guards and the locks are pinned."""
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal as D

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError

from app.common.audit import AuditLog
from app.core import timezone as tz
from app.db.session import engine
from app.modules.customers.models import CustomerCreditNotes
from app.modules.finance.accounting_models import (AccountingPeriod, ChartOfAccounts, CostCenter, CustomerWriteOff, GeneralLedger,
                                                   GLPostingFailure, WriteOffLimit)
from app.modules.finance.guards import refuse_repeat
from app.modules.finance.models import BankDeposits, Expenses, PettyCash
from app.modules.purchasing.models import SupplierAdvancePayment, SupplierPayment
from app.modules.sales.models import Invoice
from tests.integration.test_workflows.test_grn_receive_cancel import world  # noqa: F401
from tests.test_qa_purchasing_2026_10_26 import _receive, _settle, credit_world  # noqa: F401
from tests.test_security_fixes_2026_11_03 import _invoice as _purchase_invoice, _pay_body

FIN, ACC, PUR, CUS = "/api/v1/finance", "/api/v1/finance/accounting", "/api/v1/purchasing", "/api/v1/customers"
TODAY = tz.today()
T = str(TODAY)


def _uid():
    return uuid.uuid4().hex[:8]


def _acc(db, code):
    return db.query(ChartOfAccounts).filter(ChartOfAccounts.account_code == code).one()


def _net(db, kind, ref_id, prefix="10"):
    """Cash / bank still out (negative) or in (positive) for one document."""
    return sum((r.debit_amount - r.credit_amount for r in db.query(GeneralLedger).join(
        ChartOfAccounts, ChartOfAccounts.id == GeneralLedger.account_id).filter(
        GeneralLedger.reference_type == kind, GeneralLedger.reference_id == ref_id, ChartOfAccounts.account_code.like(prefix + "%"))), D(0))


def _put_cash(db, branch, amount):
    db.add(GeneralLedger(transaction_date=TODAY, posting_date=TODAY, account_id=_acc(db, "1010").id, debit_amount=D(amount), credit_amount=D(0),
                         transaction_type="Manual JE", reference_type="JE", reference_no="T", branch_code=branch.branch_code,
                         fiscal_year=TODAY.year, fiscal_period=TODAY.month, created_by=1, description="t"))
    db.flush()


def _expense(client, branch, **over):
    r = client.post(f"{FIN}/expenses", json={"expense_category": "miscellaneous", "expense_amount": 100, "branch_code": branch.branch_code,
                                             "description": _uid(), **over})
    assert r.status_code == 201, r.text
    return r.json()


def _sale(db, branch, customer, total="1000", owed="1000"):
    zero = {k: D(0) for k in ("bank_transfer_amount", "card_amex_amount", "card_mastercard_amount", "card_visa_amount", "cheque_amount", "payment_adjustments")}
    inv = Invoice(invoice_no=f"INV-T-{_uid()}", branch_code=branch.branch_code, payment_method="credit", created_date=TODAY, customer_id=customer.id,
                  approval=True, approval_status="approved", cash_amount=D(0), cheque_date=TODAY, credit_amount=D(owed), special=False,
                  created_date_time=datetime.now(), status=True, grand_total=D(total), subtotal=D(total), balance_due=D(owed), **zero)
    db.add(inv)
    db.flush()
    return inv


@pytest.fixture
def staff(api, make_user, superuser):
    """staff(branch, *permissions) -> switch the shared client to a new branch user; staff.admin() switches back."""
    def _staff(branch, *perms):
        _, token = make_user(permissions=list(perms), branches=branch if isinstance(branch, list) else [branch])
        return lambda: api(token)
    _staff.admin = lambda: api(superuser[1])
    return _staff


EXPENSE = [("expenses", a) for a in ("view", "create", "update", "delete")] + [("expense_approvals", "approve")]
JOURNAL = [("journal_entries", a) for a in ("view", "create", "update")] + [("payment_approvals", "approve")]


class TestMakerIsNotChecker:
    def test_expense(self, staff, make_branch):
        b = make_branch()
        ann, ben = staff(b, *EXPENSE), staff(b, *EXPENSE)
        e = _expense(ann(), b)
        assert ben().post(f"{FIN}/expenses/{e['id']}/submit").status_code == 200
        assert ann().post(f"{FIN}/expenses/{e['id']}/approve", json={}).status_code == 403   # entered it, a colleague submitted it
        e = _expense(ann(), b)
        assert ben().put(f"{FIN}/expenses/{e['id']}", json={"expense_amount": 90000}).status_code == 200
        ann().post(f"{FIN}/expenses/{e['id']}/submit")
        assert ben().post(f"{FIN}/expenses/{e['id']}/approve", json={}).status_code == 403   # set the amount himself
        cid = staff(b, *EXPENSE)
        assert cid().post(f"{FIN}/expenses/{e['id']}/approve", json={}).status_code == 200

    def test_journal(self, db, staff, make_branch):
        b = make_branch()
        ann, ben, cid = (staff(b, *JOURNAL) for _ in range(3))
        lines = lambda x: [{"line_number": 1, "account_id": _acc(db, "5190").id, "debit_amount": x}, {"line_number": 2, "account_id": _acc(db, "1010").id, "credit_amount": x}]  # noqa: E731
        je = ann().post(f"{ACC}/journal-entries", json={"entry_date": T, "description": _uid(), "branch_code": b.branch_code, "lines": lines(5)}).json()["id"]
        assert ben().put(f"{ACC}/journal-entries/{je}", json={"lines": lines(50000)}).status_code == 200
        assert ann().post(f"{ACC}/journal-entries/{je}/submit", json={}).status_code == 200
        assert ben().post(f"{ACC}/journal-entries/{je}/approve", json={}).status_code == 403
        assert cid().post(f"{ACC}/journal-entries/{je}/approve", json={}).status_code == 200

    def test_supplier_settlement(self, staff, credit_world):  # noqa: F811
        w = credit_world
        grn = _receive(staff.admin(), w, qty=10)
        me = staff(w["branch"], ("supplier_payments", "create"), ("supplier_payments", "update"), ("supplier_payments", "delete"))
        s = _settle(me(), w, grn["id"], 60).json()["id"]
        assert me().post(f"{PUR}/credit-settlements/{s}/verify").status_code == 403
        assert staff.admin().post(f"{PUR}/credit-settlements/{s}/verify").status_code == 200

    def test_agent_commission_and_its_payment(self, db, staff, make_branch, make_customer):
        b, other = make_branch(), make_branch()
        inv = _sale(db, b, make_customer())
        agent = make_customer(is_customer_agent=True)
        perms = [("agent_commissions", a) for a in ("view", "create", "update", "delete")] + [
            ("commission_approvals", "approve"), ("commission_payments", "view"), ("commission_payments", "create"), ("commission_payments", "update"),
            ("commission_payment_approvals", "approve")]
        ann, ben, far = staff(b, *perms), staff(b, *perms), staff(other, *perms)
        body = {"customer_agent_id": agent.id, "represented_customer_id": inv.customer_id, "invoice_id": inv.id, "invoice_amount": 1000,
                "commission_type": "AMOUNT", "commission_amount": 10}
        com = ann().post(f"{CUS}/commissions/", json=body).json()["id"]
        assert ann().post(f"{CUS}/commissions/{com}/approve").status_code == 403
        assert ben().post(f"{CUS}/commissions/{com}/approve").status_code == 200
        pay = {"customer_agent_id": agent.id, "payment_amount": 10, "payment_date": T, "payment_method": "cash", "items": [{"commission_id": com, "paid_amount": 10}]}
        assert far().post(f"{CUS}/commissions/payments/", json={**pay, "branch_code": other.branch_code}).status_code == 404   # not their sale
        p = ann().post(f"{CUS}/commissions/payments/", json={**pay, "branch_code": b.branch_code}).json()["id"]
        assert ann().post(f"{CUS}/commissions/payments/{p}/verify").status_code == 403

        c = far()
        assert [c.get(f"{CUS}/commissions/{com}").status_code, c.get(f"{CUS}/commissions/payments/{p}").status_code,
                c.post(f"{CUS}/commissions/payments/{p}/cancel").status_code] == [404] * 3
        assert com not in [x["id"] for x in c.get(f"{CUS}/commissions/", params={"limit": 1000}).json()["items"]]
        assert c.get(f"{CUS}/commissions/agent/{agent.id}/summary").json()["total_invoices"] == 0
        assert ben().post(f"{CUS}/commissions/payments/{p}/verify").status_code == 200

    def test_one_credit_invoice_sends_the_whole_payment_for_approval(self, db, superclient, make_supplier, make_branch):
        b, s = make_branch(), make_supplier()
        cash, credit = _purchase_invoice(db, s, b.branch_code), _purchase_invoice(db, s, b.branch_code)
        cash.payment_type = "cash"
        db.flush()
        r = superclient.post(f"{PUR}/invoices/pay", json=_pay_body(s, b.branch_code, [(cash.id, "10"), (credit.id, "90")], "100"))
        assert r.status_code == 201 and r.json()["status"] == "pending"


class TestSupplierMoney:
    def _advance(self, client, supplier, branch, amount=1000):
        r = client.post(f"{PUR}/supplier-advances", json={"supplier_id": supplier.id, "payment_date": T, "payment_method": "Bank Transfer", "original_amount": amount,
                                                          "branch_code": branch.branch_code, "remarks": _uid()})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    def test_returned_money_cannot_be_applied_to_goods(self, db, superclient, credit_world):  # noqa: F811
        w = credit_world
        grn = _receive(superclient, w)   # 500 owed
        i = superclient.post(f"{PUR}/supplier-advances", json={"supplier_id": w["po"].first_suppliers_id, "payment_date": T, "payment_method": "cash",
                                                              "original_amount": 1000, "branch_code": w["branch"].branch_code}).json()["id"]
        back = {"return_amount": 900, "return_date": T, "return_method": "Bank Transfer"}
        assert superclient.post(f"{PUR}/supplier-advances/{i}/return", json=back).status_code == 200
        assert superclient.post(f"{PUR}/supplier-advances/{i}/return", json=back).status_code == 400
        use = lambda x: superclient.post(f"{PUR}/supplier-advance-applications", json={"advance_id": i, "grn_id": grn["id"], "applied_amount": x, "application_date": T}).status_code  # noqa: E731
        assert use(10) == 201
        assert db.get(SupplierAdvancePayment, i).remaining_amount == 90
        assert use(91) == 400

    def test_an_advance_only_pays_its_own_supplier_and_branch(self, superclient, staff, make_supplier, make_branch, credit_world):  # noqa: F811
        w = credit_world
        grn = _receive(superclient, w)
        i = self._advance(superclient, make_supplier(), w["branch"])
        body = {"advance_id": i, "grn_id": grn["id"], "applied_amount": 10, "application_date": T}
        assert superclient.post(f"{PUR}/supplier-advance-applications", json=body).status_code == 400
        c = staff(make_branch(), ("supplier_advances", "view"), ("supplier_advances", "update"))()
        assert c.post(f"{PUR}/supplier-advance-applications", json=body).status_code == 403
        assert c.get(f"{PUR}/supplier-advances/{i}/applications").status_code == 403

    def test_deleting_an_advance_takes_its_payment_out_of_the_books(self, db, superclient, make_supplier, make_branch):
        s, b = make_supplier(), make_branch()
        i = self._advance(superclient, s, b)
        assert _net(db, "SupplierAdvance", i) == -1000
        assert superclient.delete(f"{PUR}/supplier-advances/{i}").status_code == 204
        assert _net(db, "SupplierAdvance", i) == 0
        i = self._advance(superclient, s, b)
        superclient.post(f"{PUR}/supplier-advances/{i}/return", json={"return_amount": 1, "return_date": T, "return_method": "Cash"})
        assert superclient.delete(f"{PUR}/supplier-advances/{i}").status_code == 400

    def test_verified_settlement_is_cancelled_not_deleted(self, superclient, credit_world):  # noqa: F811
        w = credit_world
        s = _settle(superclient, w, _receive(superclient, w, qty=10)["id"], 60).json()["id"]
        superclient.post(f"{PUR}/credit-settlements/{s}/verify")
        assert superclient.delete(f"{PUR}/credit-settlements/{s}").status_code == 400

    def test_second_cancel_leaves_the_invoice_alone(self, db, superclient, make_supplier, make_branch):
        s, b = make_supplier(), make_branch()
        inv = _purchase_invoice(db, s, b.branch_code)
        pay = lambda x: superclient.post(f"{PUR}/invoices/pay", json=_pay_body(s, b.branch_code, [(inv.id, x)], x)).json()["payment_id"]  # noqa: E731
        pay("60")
        p = pay("30")
        assert [superclient.post(f"{PUR}/supplier-payments/{p}/cancel", json={}).status_code for _ in range(2)] == [200, 400]
        db.refresh(inv)
        assert inv.paid_amount == 60

    def test_lists_by_supplier_follow_the_branches(self, superclient, staff, make_supplier, make_branch):
        s, mine, other = make_supplier(), make_branch(), make_branch()
        ids = {b: self._advance(superclient, s, b) for b in (mine, other)}
        c = staff(mine, ("supplier_advances", "view"), ("supplier_payments", "view"))()
        assert [a["id"] for a in c.get(f"{PUR}/suppliers/{s.id}/advances").json()] == [ids[mine]]
        assert D(str(c.get(f"{PUR}/suppliers/{s.id}/advance-balance").json()["available_balance"])) == 1000
        assert c.get(f"{PUR}/suppliers/{s.id}/payments").json() == []


class TestTill:
    def test_paid_cash_is_gone_for_the_next_document(self, db, superclient, staff, make_branch):
        b = make_branch()
        _put_cash(db, b, 1000)
        e = _expense(superclient, b, expense_amount=800)
        superclient.post(f"{FIN}/expenses/{e['id']}/submit")
        cid = staff(b, *EXPENSE)
        assert cid().post(f"{FIN}/expenses/{e['id']}/approve", json={}).status_code == 200
        r = staff.admin().post(f"{FIN}/expenses/{e['id']}/process-payment", json={"payment_method": "cash"})
        assert r.status_code == 200 and _net(db, "Expense", e["id"]) == -800
        dep = {"deposits_amount": 300, "branch_code": b.branch_code, "bank_name": "BOC", "payment_for": "cash_deposit"}
        assert staff.admin().post(f"{FIN}/bank-deposits", json=dep).status_code == 400
        d = staff.admin().post(f"{FIN}/bank-deposits", json={**dep, "deposits_amount": 200}).json()
        assert staff.admin().patch(f"{FIN}/bank-deposits/{d['id']}/verify").status_code == 200
        assert _net(db, "BankDeposit", d["id"], "1010") == -200

    def test_a_deposit_or_cheque_cannot_pose_as_a_sale(self, superclient, make_branch):
        code = make_branch().branch_code
        assert superclient.post(f"{FIN}/bank-deposits", json={"deposits_amount": 5000, "branch_code": code, "payment_for": "Sales Invoice"}).status_code == 400
        assert superclient.post(f"{FIN}/cheque-payments", json={"cheque_number": _uid(), "branch_code": code, "from": "X", "bank": "BOC", "amount": 10,
                                                                "cheque_date": T, "deposit_date": T, "payment_for": "Sales Invoice"}).status_code == 400


class TestDuplicates:
    def test_guard(self, db, make_branch):
        code = make_branch().branch_code
        same = {"branch_code": code, "deposits_amount": D("10"), "remarks": None}
        db.add(BankDeposits(deposits_amount=D("10"), branch_code=code, created_date=tz.now(), status="pending", created_at=tz.now() - timedelta(minutes=2)))
        db.flush()
        refuse_repeat(db, BankDeposits, "deposit", same)   # two minutes ago is not a double click
        db.add(BankDeposits(deposits_amount=D("10"), branch_code=code, created_date=tz.now(), status="pending"))
        db.flush()
        refuse_repeat(db, BankDeposits, "deposit", {**same, "remarks": "second bag"})
        with pytest.raises(HTTPException) as e:
            refuse_repeat(db, BankDeposits, "deposit", same)
        assert e.value.status_code == 400

    @pytest.mark.parametrize("path, body", [
        (f"{FIN}/expenses", {"expense_category": "miscellaneous", "expense_amount": 5}),
        (f"{ACC}/opening-balances", {"entry_date": T, "lines": [{"account_code": "1010", "debit": 5}, {"account_code": "3000", "credit": 5}]}),
        (f"{PUR}/supplier-payments", {"payment_date": T, "payment_method": "Cash", "payment_amount": 5, "payment_for": "other"}),
        (f"{PUR}/supplier-advances", {"payment_date": T, "payment_method": "Cash", "original_amount": 5}),
        (f"{FIN}/advance-payments", {"payment_method": "cash", "payment_amount": 5, "cheque_date": T}),
        (f"{FIN}/credit-notes", {"amount": 5, "remark": "x"}),
    ])
    def test_double_click(self, superclient, make_branch, make_supplier, make_customer, path, body):
        body = {**body, "branch_code": make_branch().branch_code, "supplier_id": make_supplier().id, "customer_id": make_customer().id}
        assert [superclient.post(path, json=body).status_code for _ in range(2)] == [201, 400]

    def test_journals_differ_by_their_accounts(self, db, superclient, make_branch):
        body = lambda code: {"entry_date": T, "description": "Rent", "branch_code": branch, "lines": [  # noqa: E731
            {"line_number": 1, "account_id": _acc(db, code).id, "debit_amount": 5}, {"line_number": 2, "account_id": _acc(db, "1010").id, "credit_amount": 5}]}
        branch = make_branch().branch_code
        assert [superclient.post(f"{ACC}/journal-entries", json=body(c)).status_code for c in ("5190", "5130", "5190")] == [201, 201, 400]

    def test_customer_part_payment(self, db, superclient, make_branch, make_customer):
        inv = _sale(db, make_branch(), make_customer())
        body = {"customer_id": inv.customer_id, "branch_code": inv.branch_code, "transactions": [
            {"payment_method": "cash", "cheque_date": T, "payment_amount": 100, "invoice_id": inv.id}]}
        url = f"{CUS}/{inv.customer_id}/credit-settlements"
        assert [superclient.post(url, json=body).status_code for _ in range(2)] == [201, 400]
        body["transactions"][0]["payment_amount"] = 150
        assert superclient.post(url, json=body).status_code == 201
        db.refresh(inv)
        assert D(str(inv.balance_due)) == 750

    def test_vendor_bill_and_cheque_are_one_piece_of_paper(self, superclient, make_branch):
        b, no = make_branch(), _uid()
        bill = {"vendor_name": "CEB", "receipt_number": no, "expense_amount": 5000}
        first = _expense(superclient, b, **bill)
        again = {"expense_category": "utilities", "branch_code": b.branch_code, "description": "again", **bill, "receipt_number": no.upper()}
        r = superclient.post(f"{FIN}/expenses", json=again)
        assert r.status_code == 400 and first["expenses_no"] in r.text
        assert superclient.post(f"{FIN}/expenses", json={**again, "vendor_name": "Water Board"}).status_code == 201
        chq = {"cheque_number": no, "branch_code": b.branch_code, "from": "Mr X", "bank": "BOC", "amount": 10, "cheque_date": T, "deposit_date": T}
        assert [superclient.post(f"{FIN}/cheque-payments", json={**chq, **o}).status_code for o in ({}, {"amount": 25, "bank": "boc"}, {"from": "Mr Y"})] == [201, 400, 201]


class TestCreditNotes:
    def test_must_fit_a_real_invoice_of_the_customer(self, db, superclient, make_branch, make_customer):
        inv, other = _sale(db, make_branch(), make_customer()), make_customer()
        post = lambda **o: superclient.post(f"{FIN}/credit-notes", json={"customer_id": inv.customer_id, "amount": 600, "remark": _uid(), "invoice_no": inv.invoice_no, **o}).status_code  # noqa: E731
        assert [post(customer_id=other.id), post(invoice_no="NOPE"), post(customer_id=2 ** 31 - 1, invoice_no=None), post(amount=1000.01)] == [400, 404, 404, 400]
        assert post() == 201
        assert post() == 400   # 600 + 600 > 1000
        inv.approval_status = "cancelled"
        db.flush()
        assert post(amount=1) == 400

    def test_other_branches_do_not_see_it(self, db, staff, make_branch, make_customer):
        mine, other, cu = make_branch(), make_branch(), make_customer()
        notes = [CustomerCreditNotes(customer_id=cu.id, amount=D(1), remark="x", date=tz.now(), invoice_no=_sale(db, b, cu).invoice_no if b else None) for b in (mine, other, None)]
        db.add_all(notes)
        db.flush()
        c = staff(mine, ("credit_notes", "view"))()
        for url in (f"{FIN}/customers/{cu.id}/credit-notes", f"{FIN}/credit-notes?customer_id={cu.id}"):
            assert {n["id"] for n in c.get(url).json()} == {notes[0].id, notes[2].id}
        assert [c.get(f"{FIN}/credit-notes/{n.id}").status_code for n in notes] == [200, 404, 200]


class TestAccess:
    def test_write_off_limit_counts_per_invoice_and_is_not_set_by_its_own_group(self, db, api, make_user, make_branch, make_customer):
        from app.auth.models import Group
        b = make_branch()
        inv = _sale(db, b, make_customer())
        user, token = make_user(permissions=[("journal_entries", "create"), ("chart_of_accounts", "update")], branches=[b])
        group = Group(name=_uid())
        user.groups.append(group)
        db.flush()
        db.add(WriteOffLimit(group_id=group.id, max_amount=D(100)))
        db.flush()
        c = api(token)
        off = lambda x: c.post(f"{ACC}/write-offs", json={"invoice_id": inv.id, "amount": x, "reason": "small_balance"}).status_code  # noqa: E731
        assert [off(60), off(60), off(40)] == [201, 403, 201]
        assert db.query(CustomerWriteOff).filter(CustomerWriteOff.invoice_id == inv.id).count() == 2
        assert c.put(f"{ACC}/write-off-limits/{group.id}", json={"max_amount": 9999999}).status_code == 403

    def test_advance_belongs_to_the_quotations_customer_and_the_branch(self, db, superclient, staff, make_branch, make_customer):
        from app.modules.sales.quotation_models import SalesQuote
        q = db.query(SalesQuote).filter(SalesQuote.customer_id.isnot(None)).order_by(SalesQuote.id.desc()).first()
        if q is None:
            pytest.skip("no quotation in this database")
        b, cu = make_branch(), make_customer()
        body = {"customer_id": cu.id, "payment_method": "cash", "branch_code": b.branch_code, "payment_amount": 10, "cheque_date": T}
        assert superclient.post(f"{FIN}/advance-payments", json={**body, "quote_id": q.id}).status_code == 400
        superclient.post(f"{FIN}/advance-payments", json=body)
        c = staff(make_branch(), ("customer_advances", "view"))()
        assert c.get(f"{FIN}/customers/{cu.id}/advance-payments").json() == []

    def test_day_end_and_dashboard_show_only_own_branches(self, db, superclient, staff, make_branch):
        a, b, far = make_branch(), make_branch(), make_branch()
        for branch, amount in ((a, 100), (b, 20), (far, 3)):
            _put_cash(db, branch, amount)
        c = staff([a, b], ("general_ledger", "view"), ("finance_dashboard", "view"))()
        day = lambda **p: c.get(f"{ACC}/reports/day-end-reconciliation", params=p)  # noqa: E731
        assert D(str(day().json()["gl_total_debit"])) == 120
        assert D(str(day(branch_code=b.branch_code).json()["gl_total_debit"])) == 20
        assert day(branch_code=far.branch_code).status_code == 403
        assert D(str(c.get(f"{ACC}/dashboard/stats").json()["total_debit"])) == 120

    def test_bank_accounts_and_cost_centers_of_another_branch(self, db, superclient, staff, make_branch):
        mine, other = make_branch(), make_branch()
        acc = {b: superclient.post(f"{ACC}/bank-accounts", json={"name": _uid(), "branch_code": b and b.branch_code}).json()["id"] for b in (mine, other, None)}
        st = superclient.post(f"{ACC}/bank-statements", json={"bank_account_id": acc[other], "date_from": T, "date_to": T, "opening_balance": 5, "closing_balance": 10,
                                                              "lines": [{"line_date": T, "description": "x", "amount": 5}]}).json()
        cc = CostCenter(code=_uid().upper(), name="x", branch_code=other.branch_code, is_active=True, is_branch_default=False)
        db.add(cc)
        db.flush()
        c = staff(mine, ("general_ledger", "view"), ("journal_entries", "create"), ("chart_of_accounts", "update"))()
        ids = {x["id"] for x in c.get(f"{ACC}/bank-accounts").json()}
        assert acc[mine] in ids and acc[None] in ids and acc[other] not in ids
        line = st["lines"][0]["id"]
        calls = [c.get(f"{ACC}/bank-accounts/{acc[other]}/statements"), c.get(f"{ACC}/bank-statements/{st['id']}"), c.delete(f"{ACC}/bank-statements/{st['id']}"),
                 c.post(f"{ACC}/bank-statements/{st['id']}/finish"), c.put(f"{ACC}/bank-accounts/{acc[other]}", json={"notes": "x"}),
                 c.post(f"{ACC}/bank-statement-lines/{line}/create-entry", json={"account_id": _acc(db, "5190").id}),
                 c.put(f"{ACC}/cost-centers/{cc.id}", json={"name": "mine now"})]
        assert [r.status_code for r in calls] == [404] * 7

    def test_card_payment_names_an_invoice_you_can_see(self, db, superclient, staff, make_branch, make_customer):
        inv = _sale(db, make_branch(), make_customer())
        body = {"card_type": "VISA", "amount": 10, "ref_number": _uid(), "invoice_no": inv.invoice_no}
        i = superclient.post(f"{FIN}/card-payments", json=body).json()["id"]
        assert superclient.post(f"{FIN}/card-payments", json={**body, "invoice_no": "NOPE"}).status_code == 404
        c = staff(make_branch(), ("card_payments", "view"), ("card_payments", "create"))()
        assert [c.get(f"{FIN}/card-payments/{i}").status_code, c.post(f"{FIN}/card-payments", json=body).status_code] == [404, 403]

    def test_voucher_refund(self, db, staff, make_branch):
        b = make_branch()
        v = staff.admin().post(f"{CUS}/vouchers/", json={"barcode_no": _uid(), "amount": 500, "valid_period_in_months": 6, "payment_method": "cash",
                                                         "branch_code": b.branch_code}).json()["id"]
        far = staff(make_branch(), ("gift_vouchers", "delete"), ("gift_vouchers", "update"))
        assert far().delete(f"{CUS}/vouchers/{v}").status_code == 404
        assert [staff.admin().delete(f"{CUS}/vouchers/{v}").status_code for _ in range(2)] == [200, 404]
        assert _net(db, "GiftVoucherRefund", v) == -500
        assert db.query(AuditLog.action).filter(AuditLog.entity_type == "gift_voucher", AuditLog.entity_id == v).order_by(AuditLog.id).all() == [("create",), ("refund",)]

    def test_csv_exports_are_reachable(self, superclient):
        for name in ("expenses", "bank-deposits", "cashbook"):
            r = superclient.get(f"{FIN}/{name}/export-csv", params={"branch_code": "NOPE"})
            assert r.status_code == 200 and "csv" in r.headers["content-type"]


class TestTrail:
    def test_setup_changes_and_ignored_postings_are_logged(self, db, superclient):
        before = db.query(AuditLog.id).order_by(AuditLog.id.desc()).limit(1).scalar() or 0
        assert superclient.put(f"{ACC}/posting-rules/OTHER_INCOME", json={"account_id": _acc(db, "4190").id}).status_code == 200
        assert superclient.delete(f"{ACC}/posting-rules/OTHER_INCOME").status_code == 200
        fail = GLPostingFailure(reference_type="Expense", reference_id=1, source_module="finance", payload="[]", error_code="x", error_message="x", status="pending", attempts=1)
        db.add(fail)
        db.flush()
        assert [superclient.post(f"{ACC}/posting-failures/{fail.id}/ignore").status_code for _ in range(2)] == [200, 400]
        logged = {(a.entity_type, a.action) for a in db.query(AuditLog).filter(AuditLog.id > before)}
        assert {("posting_rule", "update"), ("posting_rule", "delete"), ("gl_posting_failure", "ignore")} <= logged


class TestLocks:
    @pytest.mark.parametrize("kind", ["petty cash", "commission"])
    def test_database_refuses_the_second_row(self, db, make_branch, make_customer, kind):
        from app.modules.customers.commission_models import CustomerAgentCommission
        b, cu = make_branch(), make_customer()
        inv = _sale(db, b, cu)
        row = {"petty cash": lambda: PettyCash(petty_cash_no=_uid(), opening_balance=1, current_balance=1, branch_code=b.branch_code, opened_date=TODAY, status="active", created_date=tz.now()),
               "commission": lambda: CustomerAgentCommission(invoice_id=inv.id, customer_agent_id=cu.id, represented_customer_id=cu.id, invoice_amount=1, commission_type="AMOUNT",
                                                             commission_amount=1, status="pending")}[kind]
        db.add(row())
        db.flush()
        db.add(row())
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

    def test_a_posting_holds_its_period_open(self, db):
        """Closing a period waits for a document being posted into it."""
        from app.modules.finance.gl_posting_service import GLPostingService
        with engine.connect() as other:   # committed periods only: another session must see the row
            row = other.execute(text("SELECT id, fiscal_year, period_number FROM accounting_periods LIMIT 1")).first()
        if row is None:
            pytest.skip("no accounting periods in this database")
        GLPostingService(db)._period_status(row.fiscal_year, row.period_number)
        with engine.connect() as closer:
            with pytest.raises(OperationalError):
                closer.execute(text("SELECT id FROM accounting_periods WHERE id = :i FOR UPDATE NOWAIT"), {"i": row.id})
            closer.rollback()

    @pytest.mark.parametrize("model, make", [
        (Expenses, "expense"), (SupplierPayment, "payment"), (SupplierAdvancePayment, "advance")])
    def test_changes_take_the_row_first(self, db, superclient, make_branch, make_supplier, model, make):
        """Every change of a money document reads it FOR UPDATE (the races of 2026-12-29 read it without)."""
        b, s, seen = make_branch(), make_supplier(), []
        i = {"expense": lambda: _expense(superclient, b)["id"],
             "payment": lambda: superclient.post(f"{PUR}/supplier-payments", json={"supplier_id": s.id, "payment_date": T, "payment_method": "Cash", "payment_amount": 5,
                                                                                   "branch_code": b.branch_code, "payment_for": "other"}).json()["id"],
             "advance": lambda: TestSupplierMoney()._advance(superclient, s, b)}[make]()
        from sqlalchemy import event
        table = model.__tablename__

        def watch(conn, cur, statement, *_):
            if f"FROM {table}" in statement and "FOR UPDATE" in statement:
                seen.append(1)
        event.listen(engine, "before_cursor_execute", watch)
        try:
            for call in {"expense": [("PUT", f"{FIN}/expenses/{i}", {"remarks": "x"}), ("DELETE", f"{FIN}/expenses/{i}", None)],
                         "payment": [("POST", f"{PUR}/supplier-payments/{i}/cancel", {}), ("DELETE", f"{PUR}/supplier-payments/{i}", None)],
                         "advance": [("POST", f"{PUR}/supplier-advances/{i}/return", {"return_amount": 1, "return_date": T, "return_method": "Cash"}),
                                     ("DELETE", f"{PUR}/supplier-advances/{i}", None)]}[make]:
                seen.clear()
                superclient.request(call[0], call[1], json=call[2])
                assert seen, call[:2]
        finally:
            event.remove(engine, "before_cursor_execute", watch)


def test_periods_of_a_year_are_held_while_it_is_closed(db, superuser):
    """No sale can slip into the year between adding it up and closing it."""
    from app.modules.finance import accounting_schemas as schemas
    from app.modules.finance.accounting_service import AccountingPeriodService
    year = db.query(AccountingPeriod.fiscal_year).order_by(AccountingPeriod.fiscal_year.desc()).limit(1).scalar()
    if year is None or year < date.today().year:
        pytest.skip("needs a year that has not ended")
    with pytest.raises(HTTPException):   # not over yet: refused, but only after taking the periods
        AccountingPeriodService(db).create_year_end_closing_entries(schemas.YearEndCloseRequest(fiscal_year=year), closed_by=superuser[0].id)
    with engine.connect() as poster:
        with pytest.raises(OperationalError):
            poster.execute(text("SELECT id FROM accounting_periods WHERE fiscal_year = :y FOR SHARE NOWAIT"), {"y": year})
        poster.rollback()
