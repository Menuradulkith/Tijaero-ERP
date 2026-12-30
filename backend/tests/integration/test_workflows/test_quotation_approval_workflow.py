"""Quotations need no approval, and purchase / sales orders are not made from them. Only the older ones that were
approved before that rule can still have orders made from them (even after a first partial one)."""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException

from app.modules.purchasing import schemas as po_schemas
from app.modules.purchasing import service as po_service_module
from app.modules.sales.quotation_schemas import (
    CreatePartialSORequest,
    PartialSOItemRequest,
    QuoteTypeEnum,
    SalesQuoteCreate,
    SalesQuoteItemCreate,
)
from app.modules.sales.quotation_service import SalesQuoteService
from tests.conftest import allow_orders, item_id_for


SERVICE = SalesQuoteService()


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _quote_item(product_id, *, qty=10, price=200.0, minimum=100.0):
    return SalesQuoteItemCreate(
        product_id=product_id,
        quantity=qty,
        selling_price=price,
        minimum_selling_price=minimum,
        warrenty_month="0",
    )


def _quote_create(branch_code, customer_id, items):
    return SalesQuoteCreate(
        quote_type=QuoteTypeEnum.QUOTATION,
        branch_code=branch_code,
        customer_id=customer_id,
        valid_until=date.today() + timedelta(days=30),
        items=items,
    )


def _po_group_for_quote_item(branch_code, supplier_id, quote_item, *, unit_price="100.00"):
    return po_schemas.PurchasingOrderCreate(
        branch_code=branch_code,
        payment_method="non_credit",
        purchasing_order_date=date.today(),
        good_received_note_date=date.today(),
        first_suppliers_id=supplier_id,
        sales_quote_id=quote_item.quote_id,
        items=[
            po_schemas.PurchasingOrderItemCreate(
                material_id=item_id_for(quote_item.product_id, supplier_id, Decimal(unit_price)),
                quantity=quote_item.quantity,
                unit_price=Decimal(unit_price),
                warrenty_month="0",
                quote_item_id=quote_item.id,
            )
        ],
    )


class TestOnlyOlderQuotesHaveOrders:
    def test_po_creation_rejected_for_unsent_quote(
        self, db, make_branch, make_customer, make_supplier, make_product
    ):
        branch, customer, product = make_branch(), make_customer(), make_product()
        supplier = make_supplier()
        quote = SERVICE.create_quote(db, _quote_create(branch.branch_code, customer.id, [_quote_item(product.id, qty=20)]))
        quote_item = quote.items[0]

        svc = po_service_module.PurchasingOrderService(db)
        with pytest.raises(HTTPException) as exc:
            svc.create_order_batch(
                [_po_group_for_quote_item(branch.branch_code, supplier.id, quote_item)], created_by=1
            )
        assert exc.value.status_code == 400
        assert "not been sent" in exc.value.detail

    def test_po_creation_succeeds_for_an_older_quote(
        self, db, make_branch, make_customer, make_supplier, make_product
    ):
        branch, customer, product = make_branch(), make_customer(), make_product()
        supplier = make_supplier()
        quote = SERVICE.create_quote(db, _quote_create(branch.branch_code, customer.id, [_quote_item(product.id, qty=20)]))
        SERVICE.mark_as_sent(db, quote.id, user_id=1)
        allow_orders(quote.id)
        db.refresh(quote, attribute_names=["items"])
        quote_item = quote.items[0]

        svc = po_service_module.PurchasingOrderService(db)
        batch_id, orders = svc.create_order_batch(
            [_po_group_for_quote_item(branch.branch_code, supplier.id, quote_item)], created_by=1
        )
        assert len(orders) == 1

    def test_po_creation_still_succeeds_after_quote_moves_to_partially_processed(
        self, db, make_branch, make_customer, make_supplier, make_product
    ):
        """Once some items are fulfilled the header status moves on to
        partially_processed — the `approval` flag (not `status`) must still
        gate remaining PO/SO creation."""
        branch, customer = make_branch(), make_customer()
        product_a, product_b = make_product(), make_product()
        supplier_a, supplier_b = make_supplier(), make_supplier()
        quote = SERVICE.create_quote(
            db,
            _quote_create(branch.branch_code, customer.id, [_quote_item(product_a.id, qty=10), _quote_item(product_b.id, qty=5)]),
        )
        SERVICE.mark_as_sent(db, quote.id, user_id=1)
        allow_orders(quote.id)
        db.refresh(quote, attribute_names=["items"])
        items_by_product = {i.product_id: i for i in quote.items}

        svc = po_service_module.PurchasingOrderService(db)
        svc.create_order_batch(
            [_po_group_for_quote_item(branch.branch_code, supplier_a.id, items_by_product[product_a.id])],
            created_by=1,
        )

        db.refresh(quote)
        assert quote.status == "partially_processed"
        assert quote.approval is True

        # Second product still un-fulfilled — must still be creatable.
        db.refresh(quote, attribute_names=["items"])
        items_by_product = {i.product_id: i for i in quote.items}
        batch_id, orders = svc.create_order_batch(
            [_po_group_for_quote_item(branch.branch_code, supplier_b.id, items_by_product[product_b.id])],
            created_by=1,
        )
        assert len(orders) == 1

    def test_so_creation_rejected_for_unsent_quote(
        self, db, make_branch, make_customer, make_product
    ):
        branch, customer, product = make_branch(), make_customer(), make_product()
        quote = SERVICE.create_quote(db, _quote_create(branch.branch_code, customer.id, [_quote_item(product.id, qty=5)]))
        quote_item = quote.items[0]

        request = CreatePartialSORequest(items=[PartialSOItemRequest(item_id=quote_item.id, quantity=5)])
        with pytest.raises(HTTPException) as exc:
            SERVICE.create_partial_so(db, quote.id, request, created_by=1)
        assert exc.value.status_code == 400
        assert "not been sent" in exc.value.detail


class TestQuoteNumberGenerationAfterRevision:
    """Regression test: an older revision's quote_no (e.g. "QT-BR-26000003-R2")
    matches the same branch/year LIKE pattern as ordinary quotes. Before the
    fix, get_next_quote_number picked that revision row as the "last quote",
    failed to parse a sequence number out of its "-R<n>" suffix, and silently
    fell back to sequence 1 — colliding with the first quote ever created in
    that bucket and surfacing as "A duplicate record was detected" on the
    very next save."""

    def test_new_quote_gets_unique_number_after_a_revision_exists(
        self, db, make_branch, make_customer, make_product
    ):
        branch, customer, product = make_branch(), make_customer(), make_product()

        first = SERVICE.create_quote(db, _quote_create(branch.branch_code, customer.id, [_quote_item(product.id)]))
        revision = SERVICE.create_quote(db, _quote_create(branch.branch_code, customer.id, [_quote_item(product.id)]))
        revision.quote_no = f"{first.quote_no}-R2"  # revisions are not made any more, but the old ones are kept
        db.flush()

        second = SERVICE.create_quote(db, _quote_create(branch.branch_code, customer.id, [_quote_item(product.id)]))

        assert second.quote_no != first.quote_no
        assert not second.quote_no.endswith(tuple(f"-R{n}" for n in range(1, 10)))
