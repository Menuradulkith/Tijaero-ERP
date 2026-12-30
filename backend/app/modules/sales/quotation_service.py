from datetime import date, datetime
from decimal import Decimal
from typing import List, Optional, Tuple
from app.core import timezone as tz
from app.core.money import line_amounts, money

from app.modules.common.approval_service import ApprovalStatus
from app.modules.sales.models import Invoice, InvoiceItems
from app.modules.sales.quotation_costs import quote_unit_costs
from app.modules.sales.quotation_models import (DiscountType, QuoteStatus,
                                                SalesQuote,
                                                SalesQuoteItem)
from app.modules.sales.quotation_repository import sales_quote_repository
from app.modules.sales.quotation_schemas import (ConvertToInvoiceRequest,
                                                 CreatePartialSORequest,
                                                 CancelQuoteItemRequest,
                                                 DiscountTypeEnum,
                                                 QuoteStatusEnum,
                                                 QuoteTypeEnum,
                                                 SalesQuoteCreate,
                                                 SalesQuoteFilter,
                                                 SalesQuoteItemCreate,
                                                 SalesQuoteStatusUpdate,
                                                 SalesQuoteUpdate)
from fastapi import HTTPException, status
from sqlalchemy import func, text
from sqlalchemy.orm import Session
from app.common.site import MAIN_SITE, doc_prefix


class SalesQuoteService:
    """Service layer for Sales Quote business logic"""
    
    def __init__(self):
        self.repository = sales_quote_repository
    
    # ==================== CRUD Operations ====================
    
    def get_all_quotes(
        self,
        db: Session,
        skip: int = 0,
        limit: int = 100,
        quote_type: Optional[str] = None
    ) -> List[SalesQuote]:
        """Get all quotes"""
        quotes = self.repository.get_all(db, skip, limit, quote_type)
        self._attach_user_names(db, quotes)
        return quotes
    
    def get_quote_by_id(self, db: Session, quote_id: int) -> Optional[SalesQuote]:
        """Get quote by ID"""
        quote = self.repository.get_by_id_with_items(db, quote_id)
        if quote:
            self._expire_if_due(db, quote)
            self._attach_related_purchase_orders(db, quote)
            self._attach_user_names(db, [quote])
        return quote

    def _attach_user_names(self, db: Session, quotes: List[SalesQuote]) -> None:
        """Resolve created_by/updated_by ids to display names, in one batched
        query (same pattern as SupplierService._attach_user_names), for the
        quote detail page's Activity History section."""
        from app.auth.models import User

        user_ids = {uid for q in quotes for uid in (q.created_by, q.updated_by) if uid}
        if not user_ids:
            for q in quotes:
                q.created_by_name = None
                q.updated_by_name = None
            return

        users = db.query(User).filter(User.id.in_(user_ids)).all()
        name_map = {
            u.id: (f"{u.first_name or ''} {u.last_name or ''}".strip() or u.username)
            for u in users
        }
        for q in quotes:
            q.created_by_name = name_map.get(q.created_by)
            q.updated_by_name = name_map.get(q.updated_by)

    def _attach_related_purchase_orders(self, db: Session, quote: SalesQuote) -> None:
        """Stamp quote.related_purchase_orders — every PO generated from this
        quote, for the quote detail page's traceability panel."""
        from sqlalchemy.orm import joinedload
        from sqlalchemy import func
        from app.modules.purchasing.models import PurchasingOrder, PurchasingOrderItems, GoodReceivedItems

        orders = (
            db.query(PurchasingOrder)
            .options(joinedload(PurchasingOrder.first_supplier), joinedload(PurchasingOrder.items))
            .filter(PurchasingOrder.sales_quote_id == quote.id)
            .order_by(PurchasingOrder.id)
            .all()
        )

        po_ids = [po.id for po in orders]
        received_by_po = {}
        if po_ids:
            rows = (
                db.query(PurchasingOrderItems.purchasingorders_id, func.coalesce(func.sum(GoodReceivedItems.quantity), 0))
                .join(GoodReceivedItems, GoodReceivedItems.purchasing_order_items_id == PurchasingOrderItems.id)
                .filter(
                    PurchasingOrderItems.purchasingorders_id.in_(po_ids),
                    GoodReceivedItems.active == True,
                )
                .group_by(PurchasingOrderItems.purchasingorders_id)
                .all()
            )
            received_by_po = {po_id: count for po_id, count in rows}

        quote.related_purchase_orders = [
            {
                "id": po.id,
                "purchasing_order_no": po.purchasing_order_no,
                "status": po.status,
                "supplier_name": po.first_supplier.company_name if po.first_supplier else None,
                "ordered_quantity": sum((i.quantity for i in po.items), 0),
                "received_quantity": received_by_po.get(po.id, 0),
            }
            for po in orders
        ]
    
    def get_quote_by_no(self, db: Session, quote_no: str) -> Optional[SalesQuote]:
        """Get quote by quote number"""
        return self.repository.get_by_quote_no(db, quote_no)
    
    def get_filtered_quotes(
        self,
        db: Session,
        filters: SalesQuoteFilter,
        page: int = 1,
        per_page: int = 20
    ) -> Tuple[List[SalesQuote], int, int]:
        """Get filtered quotes with pagination"""
        # Lazily flip any quote past its valid_until date to "expired" before
        # listing, so the list is right even between two runs of the hourly job
        # (notifications/scheduler.py).
        self.mark_expired_quotes(db)
        skip = (page - 1) * per_page
        quotes, total = self.repository.get_filtered(db, filters, skip, per_page)
        pages = (total + per_page - 1) // per_page
        self._attach_user_names(db, quotes)
        return quotes, total, pages
    
    def create_quote(
        self,
        db: Session,
        quote_data: SalesQuoteCreate,
        created_by: Optional[int] = None
    ) -> SalesQuote:
        """Create a new quote"""
        
        # ── Validate branch is active ──
        from app.common.branch_validation import validate_branch_is_active
        validate_branch_is_active(db, quote_data.branch_code)

        # ── Validate customer is active ──
        from app.modules.customers.models import Customer
        customer = db.query(Customer).filter(Customer.id == quote_data.customer_id).first()
        if not customer:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Customer with id {quote_data.customer_id} not found"
            )
        # A draft customer may get a quotation; the order made from it needs an active customer.
        if not customer.active and not customer.is_draft:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Customer '{customer.customer_name}' {customer.not_active_reason()} before creating a quotation."
            )


        from app.modules.products.active import ensure_products_active
        ensure_products_active(db, (i.product_id for i in quote_data.items), "adding it to a quotation")

        # Generate quote number
        quote_no = self.repository.get_next_quote_number(
            db, 
            quote_data.quote_type.value,
            quote_data.branch_code
        )
        
        # Determine is_estimate based on quote_type
        is_estimate = quote_data.quote_type == QuoteTypeEnum.QUOTATION
        
        # Create quote object
        now = tz.now()
        quote = SalesQuote(
            quote_no=quote_no,
            quote_type=quote_data.quote_type.value,
            branch_code=quote_data.branch_code,
            customer_id=quote_data.customer_id,
            sale_rep_id=quote_data.sale_rep_id if quote_data.sale_rep_id else None,
            created_date=now.date(),
            created_date_time=now,
            valid_until=quote_data.valid_until,
            expected_delivery_date=quote_data.expected_delivery_date,
            payment_term_days=quote_data.payment_term_days,
            shipment_method=quote_data.shipment_method.value if quote_data.shipment_method else None,
            status=QuoteStatus.CREATED.value,
            approval=False,  # only older quotations have it: purchase / sales orders are not made from quotations
            is_estimate=is_estimate,
            remarks=quote_data.remarks,
            customer_notes=quote_data.customer_notes,
            special=quote_data.special,
            discount_type=quote_data.discount_type.value if quote_data.discount_type else 'none',
            discount_percentage=quote_data.discount_value or 0,
            tax_mode=quote_data.tax_mode or 'none',
            tax_rate=quote_data.tax_rate or 0,
            total_amount=0,
            created_by=created_by,
            updated_by=created_by,
        )
        
        # Add items
        costs = quote_unit_costs(db, (i.product_id for i in quote_data.items))
        for item_data in quote_data.items:
            item = self._create_quote_item(item_data, now, costs.get(item_data.product_id))
            quote.items.append(item)
        
        # Calculate totals
        self._calculate_quote_totals(quote)
        self._check_discount(quote)
        
        # Save to database
        created = self.repository.create(db, quote)

        from app.common.audit import log_audit
        log_audit(
            db,
            user_id=created_by or 0,
            action="create",
            entity_type="quotation",
            entity_id=created.id,
            changes={"quote_no": created.quote_no},
        )
        db.commit()

        db.refresh(created)

        return created

    def update_quote(
        self,
        db: Session,
        quote_id: int,
        quote_data: SalesQuoteUpdate,
        user_id: Optional[int] = None
    ) -> SalesQuote:
        """Update an existing quote"""
        # Lock the quote row to prevent concurrent edits from clobbering each other
        quote = db.query(SalesQuote).filter(
            SalesQuote.id == quote_id
        ).with_for_update().first()

        if not quote:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Quote with ID {quote_id} not found"
            )
        
        self._expire_if_due(db, quote)
        if quote.status != QuoteStatus.CREATED.value or quote.submitted_date:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Only a quotation that was not sent yet can be edited (this one is '{quote.status}'). Clone it to make a new one.",
            )
        from app.common.concurrency import ensure_not_stale
        ensure_not_stale(quote.updated_at, None, f"Quotation {quote.quote_no}", quote_data.expected_version)

        # ── Validate customer is active (if customer is being changed) ──
        update_dict = quote_data.model_dump(exclude_unset=True, exclude={'items', 'expected_version'})
        today_ = tz.today()
        if 'valid_until' in update_dict and update_dict['valid_until'] != quote.valid_until and update_dict['valid_until'] < today_:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Expiry date cannot be moved into the past")
        if update_dict.get('expected_delivery_date') and update_dict['expected_delivery_date'] != quote.expected_delivery_date and update_dict['expected_delivery_date'] < today_:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Requested delivery date cannot be moved into the past")
        if 'branch_code' in update_dict and update_dict['branch_code'] != quote.branch_code:
            from app.common.branch_validation import validate_branch_is_active
            validate_branch_is_active(db, update_dict['branch_code'])
        if 'customer_id' in update_dict:
            from app.modules.customers.models import Customer
            customer = db.query(Customer).filter(Customer.id == update_dict['customer_id']).first()
            if customer and not customer.active and not customer.is_draft:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Customer '{customer.customer_name}' {customer.not_active_reason()} before updating the quotation."
                )


        if quote_data.items is not None:
            from app.modules.products.active import ensure_products_active
            ensure_products_active(db, (i.product_id for i in quote_data.items), "adding it to a quotation")

        # SAL-15: the merged header must respect the same discount cap as a new quotation
        _new_type = update_dict.get('discount_type')
        _new_type = getattr(_new_type, 'value', _new_type) or (quote.discount_type or 'none')
        _new_value = update_dict['discount_value'] if update_dict.get('discount_value') is not None else (quote.discount_percentage or 0)
        if _new_type == 'percentage' and Decimal(str(_new_value)) > 100:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="A percentage discount cannot exceed 100")

        # Update fields
        update_data = quote_data.model_dump(exclude_unset=True, exclude={'items', 'expected_version'})
        before_values = {key: getattr(quote, key, None) for key in update_data}
        changed_fields = set(update_data.keys())
        for key, value in update_data.items():
            if value is None:
                if key in ('expected_delivery_date', 'payment_term_days', 'shipment_method'):  # these can be cleared
                    setattr(quote, key, None)
            else:
                if key in ('discount_type', 'shipment_method'):
                    setattr(quote, key, value.value)
                elif key == 'discount_value':
                    setattr(quote, 'discount_percentage', value)
                else:
                    setattr(quote, key, value)

        # Update items if provided
        item_changes = []
        if quote_data.items is not None:
            before_items = [
                {"product_id": i.product_id, "quantity": i.quantity, "unit_price": float(i.selling_price)}
                for i in quote.items
            ]
            after_items = [
                {"product_id": i.product_id, "quantity": i.quantity, "unit_price": float(i.selling_price)}
                for i in quote_data.items
            ]
            from app.common.audit import diff_line_items
            item_changes = diff_line_items(before_items, after_items, key_field="product_id")
            if item_changes:
                changed_fields.add("items")

            # A product already quoted keeps the cost it was priced on; a new one gets today's
            costs = {i.product_id: i.unit_cost for i in quote.items if i.unit_cost is not None}
            costs.update(quote_unit_costs(db, (i.product_id for i in quote_data.items if i.product_id not in costs)))

            # Delete existing items
            self.repository.delete_items_by_quote_id(db, quote_id)

            # Add new items
            now = tz.now()
            quote.items = []
            for item_data in quote_data.items:
                item = self._create_quote_item(item_data, now, costs.get(item_data.product_id))
                quote.items.append(item)

        if (quote.tax_mode or "none") == "none":
            quote.tax_rate = 0

        # Recalculate totals
        self._calculate_quote_totals(quote)
        self._check_discount(quote)
        quote.updated_by = user_id

        updated = self.repository.update(db, quote)

        if changed_fields:
            from app.common.audit import log_audit, diff_changes
            changes = diff_changes(before_values, update_data)
            if item_changes:
                from app.modules.products.models import Product

                product_ids = {entry["key"] for entry in item_changes}
                product_names = {
                    p.id: p.name
                    for p in db.query(Product).filter(Product.id.in_(product_ids)).all()
                }
                for entry in item_changes:
                    entry["product_name"] = product_names.get(entry["key"], f"Product #{entry['key']}")
                changes["item_changes"] = item_changes
                changes.setdefault("fields", [])
                changes["fields"] = sorted(set(changes["fields"]) | {"items"})
            log_audit(
                db,
                user_id=user_id or 0,
                action="update",
                entity_type="quotation",
                entity_id=updated.id,
                changes=changes or {"fields": sorted(changed_fields)},
            )
            db.commit()

        return updated


    def update_status(
        self,
        db: Session,
        quote_id: int,
        status_update: SalesQuoteStatusUpdate,
        user_id: Optional[int] = None
    ) -> SalesQuote:
        """Update quote status"""
        # Lock the quote row to prevent concurrent status transition conflicts
        quote = db.query(SalesQuote).filter(SalesQuote.id == quote_id).with_for_update().first()

        if not quote:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Quote with ID {quote_id} not found"
            )

        new_status = status_update.status.value

        # Only a few statuses can be set by hand; the others follow from the document actions
        # (send, confirm, reject).
        manual = {QuoteStatus.ACCEPTED.value, QuoteStatus.EXPIRED.value}
        if new_status not in manual:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Status '{new_status}' cannot be set manually. Use the document action.",
            )
        if new_status == QuoteStatus.ACCEPTED.value:
            self._refuse_if_expired(db, quote)
        if new_status == QuoteStatus.ACCEPTED.value and (not quote.approval or quote.status not in (QuoteStatus.APPROVED.value, QuoteStatus.SENT.value)):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A quotation can only be accepted after it was sent to the customer.",
            )

        # Validate status transition
        if not self._is_valid_status_transition(quote.status, new_status):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid status transition from '{quote.status}' to '{new_status}'"
            )

        quote.status = new_status

        if status_update.remarks:
            quote.remarks = status_update.remarks

        # Set approval flag for approved status
        if new_status == QuoteStatus.APPROVED.value:
            quote.approval = True
            quote.approved_date = tz.now()

        # Track dates for workflow states
        now = tz.now()
        if new_status == QuoteStatus.SUBMITTED.value:
            quote.submitted_date = now
        elif new_status == QuoteStatus.REJECTED.value:
            quote.rejection_date = now

        updated = self.repository.update(db, quote)

        from app.common.audit import log_audit
        log_audit(
            db,
            user_id=user_id or 0,
            action="status_change",
            entity_type="quotation",
            entity_id=updated.id,
            changes={"status": new_status},
        )
        db.commit()

        return updated

    def submit_to_customer(self, db: Session, quote_id: int) -> SalesQuote:
        """Submit quote to customer - updates status and sets submitted_date"""
        # Lock the quote row to prevent concurrent status changes
        quote = db.query(SalesQuote).filter(SalesQuote.id == quote_id).with_for_update().first()
        if not quote:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Quote with ID {quote_id} not found"
            )
        
        self._refuse_if_expired(db, quote)
        if quote.status not in (QuoteStatus.CREATED.value, QuoteStatus.SENT.value, QuoteStatus.APPROVED.value):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot submit quote in '{quote.status}' status."
            )
        
        now = tz.now()
        quote.status = QuoteStatus.SUBMITTED.value
        quote.submitted_date = now
        
        return self.repository.update(db, quote)
    
    def mark_under_review(self, db: Session, quote_id: int) -> SalesQuote:
        """Mark quote as under review by customer"""
        # Lock the quote row to prevent concurrent status changes
        quote = db.query(SalesQuote).filter(SalesQuote.id == quote_id).with_for_update().first()
        if not quote:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Quote with ID {quote_id} not found"
            )
        
        if quote.status != QuoteStatus.SUBMITTED.value:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot mark as under_review from '{quote.status}'. Must be submitted first."
            )
        
        quote.status = QuoteStatus.UNDER_REVIEW.value
        return self.repository.update(db, quote)
    
    def customer_approve(self, db: Session, quote_id: int, approved_by: Optional[str] = None, remarks: Optional[str] = None) -> SalesQuote:
        """Customer approves the quotation - ready to convert"""
        # Lock the quote row to prevent concurrent double-approval
        quote = db.query(SalesQuote).filter(SalesQuote.id == quote_id).with_for_update().first()
        if not quote:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Quote with ID {quote_id} not found"
            )
        
        self._refuse_if_expired(db, quote)
        valid_from = [
            QuoteStatus.SUBMITTED.value, QuoteStatus.UNDER_REVIEW.value,
            QuoteStatus.SENT.value,
        ]
        if quote.status not in valid_from or not quote.approval:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot approve from '{quote.status}'. It must be internally approved and submitted, under review or sent."
            )
        
        now = tz.now()
        quote.status = QuoteStatus.APPROVED.value
        quote.approval = True
        quote.approved_date = now
        if approved_by:
            quote.approved_by_customer = approved_by
        if remarks:
            quote.remarks = remarks
        
        return self.repository.update(db, quote)
    
    def reject_quote(self, db: Session, quote_id: int, reason: Optional[str] = None, cancel_linked_po: bool = False, user_id: Optional[int] = None) -> SalesQuote:
        """Reject a quote with optional reason and optional PO cancellation"""
        # Lock the quote row to prevent concurrent approve/reject race
        quote = db.query(SalesQuote).filter(SalesQuote.id == quote_id).with_for_update().first()
        if not quote:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Quote with ID {quote_id} not found"
            )
        
        if not (reason or "").strip():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="A rejection reason is required")
        reason = reason.strip()
        self._expire_if_due(db, quote)
        if quote.status != QuoteStatus.SENT.value:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Only a quotation that was sent to the customer and not answered yet can be rejected (this one is '{quote.status}').",
            )
        
        now = tz.now()
        quote.status = QuoteStatus.REJECTED.value
        quote.rejection_date = now
        if reason:
            quote.rejection_reason = reason
            quote.remarks = reason
        
        # Handle linked PO cancellation if requested
        if cancel_linked_po and quote.linked_po_id:
            from app.modules.purchasing.models import PurchasingOrder
            linked_po = db.query(PurchasingOrder).filter(
                PurchasingOrder.id == quote.linked_po_id
            ).first()
            if linked_po and linked_po.status in ['pending', 'approved']:
                linked_po.status = 'cancelled'
                linked_po.remarks = f"Cancelled due to quotation {quote.quote_no} rejection"

        updated = self.repository.update(db, quote)

        if cancel_linked_po:
            # Abandoning procurement for this rejected quote — release any
            # stock already received and reserved for it. Best-effort: the
            # rejection itself is already committed above, so a failure here
            # shouldn't surface as a 500 — it just needs manual follow-up via
            # the release_reservation endpoint.
            try:
                self._release_reservations_for_items(db, [i.id for i in quote.items], user_id=user_id)
            except Exception as e:
                import logging
                logging.getLogger(__name__).warning(
                    f"Failed to release stock reservations for rejected quote {quote.id}: {e}"
                )

        from app.common.audit import log_audit
        log_audit(
            db,
            user_id=user_id or 0,
            action="reject",
            entity_type="quotation",
            entity_id=updated.id,
            changes={"reason": reason},
        )
        db.commit()

        return updated

    def mark_as_sent(self, db: Session, quote_id: int, user_id: Optional[int] = None) -> SalesQuote:
        """Created -> sent. From here on the quotation is locked; the customer confirms or rejects it."""
        quote = db.query(SalesQuote).filter(SalesQuote.id == quote_id).with_for_update().first()
        if not quote:
            raise HTTPException(status_code=404, detail=f"Quote {quote_id} not found")
        self._refuse_if_expired(db, quote)
        if quote.submitted_date:
            raise HTTPException(status_code=400, detail="This quotation was already sent to the customer")
        if quote.status != QuoteStatus.CREATED.value:
            raise HTTPException(status_code=400, detail=f"Cannot send a quotation that is '{quote.status}'")
        from app.modules.products.active import ensure_products_active
        ensure_products_active(
            db, (i.product_id for i in quote.items if i.item_status != "cancelled"), "sending the quotation"
        )
        quote.submitted_date = tz.now()
        quote.status = QuoteStatus.SENT.value
        updated = self.repository.update(db, quote)
        from app.common.audit import log_audit
        log_audit(db, user_id=user_id or 0, action="status_change", entity_type="quotation", entity_id=updated.id,
                  changes={"status": updated.status})
        db.commit()
        return updated

    def confirm_quote(self, db: Session, quote_id: int, user_id: Optional[int] = None) -> SalesQuote:
        """Sent -> confirmed: the customer accepted the quotation."""
        quote = db.query(SalesQuote).filter(SalesQuote.id == quote_id).with_for_update().first()
        if not quote:
            raise HTTPException(status_code=404, detail=f"Quote {quote_id} not found")
        self._refuse_if_expired(db, quote)
        if quote.status == QuoteStatus.CONFIRMED.value:
            raise HTTPException(status_code=400, detail="This quotation is already confirmed")
        if quote.status != QuoteStatus.SENT.value:
            raise HTTPException(status_code=400, detail=f"Only a quotation that was sent to the customer can be confirmed (this one is '{quote.status}')")
        quote.confirmed_date = tz.now()
        quote.status = QuoteStatus.CONFIRMED.value
        updated = self.repository.update(db, quote)
        from app.common.audit import log_audit
        log_audit(db, user_id=user_id or 0, action="confirm", entity_type="quotation", entity_id=updated.id,
                  changes={"status": updated.status})
        db.commit()
        return updated

    def mark_as_accepted(self, db: Session, quote_id: int) -> SalesQuote:
        """Mark quote as accepted by customer"""
        return self.update_status(
            db, quote_id,
            SalesQuoteStatusUpdate(status=QuoteStatusEnum.ACCEPTED)
        )
    

    def _release_reservations_for_items(
        self, db: Session, item_ids: List[int], user_id: Optional[int] = None
    ) -> int:
        from app.modules.inventory.service import SalesStockService
        stock_service = SalesStockService(db)
        released = 0
        for item_id in item_ids:
            released += stock_service.release_reservation_for_quote_item(item_id, user_id=user_id)
        return released

    def release_reservation(
        self,
        db: Session,
        quote_id: int,
        item_id: Optional[int] = None,
        reason: Optional[str] = None,
        user_id: Optional[int] = None,
    ) -> dict:
        """
        Explicitly release procurement stock reserved for this quotation (or
        a single item on it) back to the available pool. Unlike cancellation,
        this does not require the quotation itself to be cancelled — it's the
        "authorized user changes/releases the reservation" business rule.
        """
        quote = db.query(SalesQuote).filter(SalesQuote.id == quote_id).with_for_update().first()
        if not quote:
            raise HTTPException(status_code=404, detail=f"Quote {quote_id} not found")
        db.refresh(quote, attribute_names=["items"])

        if item_id is not None:
            target_ids = [i.id for i in quote.items if i.id == item_id]
            if not target_ids:
                raise HTTPException(status_code=404, detail=f"Item {item_id} not found on quote {quote_id}")
        else:
            target_ids = [i.id for i in quote.items]

        from app.modules.inventory.ledger import set_stock_reference
        set_stock_reference(db, "quotation", quote.id, quote.quote_no)
        released = self._release_reservations_for_items(db, target_ids, user_id=user_id)

        from app.common.audit import log_audit
        log_audit(
            db,
            user_id=user_id or 0,
            action="release_reservation",
            entity_type="quotation",
            entity_id=quote.id,
            changes={"item_id": item_id, "units_released": released, "reason": reason},
        )
        db.commit()

        return {"quote_id": quote_id, "units_released": released}
    
    # ==================== Conversion to Invoice ====================

    def recompute_quote_status(self, db: Session, quote: SalesQuote) -> None:
        """
        Recompute the overall quote status based on item statuses.

        Logic:
          - ALL items 'so_created' or 'cancelled' (with at least one so_created) → COMPLETED
          - ANY item progressed beyond 'pending' (procurement/po_created/mo_created/itn_created/so_created) → PARTIALLY_PROCESSED
          - Otherwise leave unchanged (DRAFT / SENT)
        """
        items = quote.items
        if not items:
            return

        total  = len(items)
        terminal = sum(1 for i in items if i.item_status in ("so_created", "cancelled"))
        in_so  = sum(1 for i in items if i.item_status == "so_created")
        progressed = sum(1 for i in items if i.item_status in (
            "procurement", "po_created", "mo_created", "itn_created", "so_created"
        ))

        if terminal == total and in_so > 0:
            # All items are either SO-created or cancelled → fully done
            quote.status = QuoteStatus.COMPLETED.value
        elif progressed > 0:
            # At least one item has moved beyond pending → work in progress
            quote.status = QuoteStatus.PARTIALLY_PROCESSED.value
        elif quote.status in (QuoteStatus.PARTIALLY_PROCESSED.value, QuoteStatus.COMPLETED.value) and progressed == 0:
            # everything that had been ordered was cancelled / rejected (a cancelled sales order reopens a
            # completed quotation too): back to the sent state
            quote.status = QuoteStatus.SENT.value if quote.approval else quote.status
        # else: no work started yet — leave header as DRAFT / SENT

    def _rep_user_id(self, db: Session, quote: SalesQuote) -> Optional[int]:
        """quotes.sale_rep_id is an employees.id while invoices.sale_rep_id is an
        accounts_user.id: map the employee to its user (None when there is no rep)."""
        if not quote.sale_rep_id:
            return None
        from app.modules.employees.models import Employee
        emp = db.query(Employee).filter(Employee.id == quote.sale_rep_id).first()
        return emp.user_id if emp else None

    def _allocate_quote_item_units(self, db: Session, quote: SalesQuote, qi, quantity: int, item_ref) -> list:
        """Lock and return the physical stock units for `quantity` of a quote item:
        units reserved for this quote item first, then the branch's available pool.
        Raises 409 when real stock is short."""
        from app.modules.inventory.models import SalesStock
        from app.common.enums import StockStatus
        from app.modules.inventory.lots import FEFO_ORDER, take_units, units_in
        from app.modules.inventory.item_stock import stock_key_filter

        # Prefer units already reserved/committed to this quote item
        # (received via a PO raised specifically for this quotation) over
        # the general available pool — that stock was procured for this
        # customer and must not be taken by someone else's sale first.

        reserved_rows = (
            db.query(SalesStock)
            .filter(
                SalesStock.reserved_for_quote_item_id == qi.id,
                SalesStock.status == StockStatus.RESERVED,
                SalesStock.is_active == True,
            )
            .order_by(*FEFO_ORDER)
            .with_for_update(skip_locked=True)
            .limit(quantity)
            .all()
        )
        # Batch/none lots are split so only the needed units are consumed.
        reserved_units = take_units(db, reserved_rows, quantity)
        still_needed = quantity - units_in(reserved_units)
        extra_units = []
        if still_needed > 0:
            extra_rows = (
                db.query(SalesStock)
                .filter(
                    stock_key_filter(db, qi.product_id),
                    SalesStock.branch_code == quote.branch_code,
                    SalesStock.status == StockStatus.AVAILABLE,
                    SalesStock.is_active == True,
                )
                .order_by(*FEFO_ORDER)
                .with_for_update(skip_locked=True)
                .limit(still_needed)
                .all()
            )
            extra_units = take_units(db, extra_rows, still_needed)
        allocated_units = reserved_units + extra_units
        if units_in(allocated_units) < quantity:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Only {units_in(allocated_units)} unit(s) of item {item_ref} are actually in "
                    f"stock right now ({quantity} requested)."
                ),
            )
        return allocated_units

    @staticmethod
    def _require_active_customer(db: Session, quote: SalesQuote, action: str) -> None:
        """An order needs an active customer, even when the quotation was made for a draft."""
        from app.modules.customers.models import Customer

        customer = db.query(Customer).filter(Customer.id == quote.customer_id).first()
        if customer and not customer.active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Customer '{customer.customer_name}' {customer.not_active_reason()} before {action}.",
            )

    def create_partial_so(
        self,
        db: Session,
        quote_id: int,
        request: CreatePartialSORequest,
        created_by: Optional[int] = None,
    ) -> Invoice:
        """
        Create a Sales Order from selected items / partial quantities of a quotation.
        Updates per-item converted_qty and item_status, then recomputes quote status.
        """
        quote = db.query(SalesQuote).filter(
            SalesQuote.id == quote_id
        ).with_for_update().first()

        if not quote:
            raise HTTPException(status_code=404, detail=f"Quote {quote_id} not found")

        db.refresh(quote, attribute_names=["items"])

        self._refuse_if_expired(db, quote)
        # Quote must be in an active (non-terminal) state
        terminal = {
            QuoteStatus.REJECTED.value,
            QuoteStatus.COMPLETED.value,
        }
        if quote.status in terminal:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot create SO — quotation is in terminal status: {quote.status}"
            )

        # A Sales Order can only be created once the quotation was sent to the
        # customer. `approval` (not `status`) is the gate: once some items are
        # converted the header status moves on to partially_processed.
        if not quote.approval:
            raise HTTPException(
                status_code=400,
                detail="Cannot create SO — this quotation has not been sent to the customer yet."
            )
        self._require_active_customer(db, quote, "creating a sales order")

        from app.modules.inventory.models import SalesStock
        from app.common.enums import StockStatus

        # Build a lookup of quote items by id
        item_map = {i.id: i for i in quote.items}

        # Validate requested items, quantities, and — critically — real
        # physical stock. item_status alone (po_created/itn_created) only
        # means procurement was *initiated*, not that anything has actually
        # arrived (see check_stock_availability above for the same class of
        # bug). Lock the matching sales_stock rows here so two concurrent SO
        # conversions, or an SO conversion racing a normal POS sale, can't
        # both claim the same physical unit.
        from app.modules.products.active import ensure_products_active
        ensure_products_active(
            db, (item_map[r.item_id].product_id for r in request.items if r.item_id in item_map), "creating a sales order"
        )
        invoice_items_to_create = []  # (qi, [SalesStock, ...])
        for req_item in request.items:
            qi = item_map.get(req_item.item_id)
            if not qi:
                raise HTTPException(status_code=400, detail=f"Quote item id {req_item.item_id} not found")
            if qi.item_status == "cancelled":
                raise HTTPException(status_code=400, detail=f"Item {req_item.item_id} is already cancelled")
            if qi.item_status == "so_created":
                raise HTTPException(status_code=400, detail=f"Item {req_item.item_id} has already been converted to a Sales Order")
            remaining = qi.quantity - qi.converted_qty
            if req_item.quantity > remaining:
                raise HTTPException(
                    status_code=400,
                    detail=f"Requested qty {req_item.quantity} exceeds remaining qty {remaining} for item {req_item.item_id}"
                )

            allocated_units = self._allocate_quote_item_units(db, quote, qi, req_item.quantity, req_item.item_id)
            invoice_items_to_create.append((qi, allocated_units))

        # Generate invoice number with branch code: INV-BranchCode-YYYY-XXXXX
        now = tz.now()
        year = now.year
        branch_code = quote.branch_code or MAIN_SITE
        prefix = f"{doc_prefix('INV', branch_code)}-{year}"
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:prefix))"), {"prefix": prefix})
        last_invoice = db.query(Invoice).filter(
            Invoice.invoice_no.like(f"{doc_prefix('INV', branch_code)}-{year}-%")
        ).order_by(Invoice.id.desc()).first()
        if last_invoice:
            try:
                next_seq = int(last_invoice.invoice_no.split('-')[-1]) + 1
            except (ValueError, IndexError):
                next_seq = 1
        else:
            next_seq = 1
        invoice_no = f"{doc_prefix('INV', branch_code)}-{year}-{next_seq:05d}"

        # Create the invoice
        invoice = Invoice(
            invoice_no=invoice_no,
            branch_code=quote.branch_code,
            customer_id=quote.customer_id,
            sale_rep_id=self._rep_user_id(db, quote),
            payment_method=request.payment_method or "cash",
            cash_amount=0,
            card_visa_amount=0,
            card_mastercard_amount=0,
            card_amex_amount=0,
            cheque_amount=0,
            bank_transfer_amount=0,
            credit_amount=0,
            payment_adjustments=0,
            # NOT NULL on the invoices table regardless of payment method —
            # same "default to today" convention used by the normal invoice
            # creation path (SalesService.create_invoice) for non-cheque sales.
            cheque_date=now.date(),
            remarks=request.remarks or f"Partial SO from {quote.quote_no}",
            created_date=now.date(),
            created_date_time=now,
            special=quote.special,
            status=True,
            approval=False,
            approval_status="draft",  # submitted for approval from the Sales Orders page
            cupon_amount=0,
            source_quote_id=quote.id,
            source_quote_type=quote.quote_type,
        )
        db.add(invoice)
        db.flush()
        from app.modules.inventory.ledger import set_stock_reference
        set_stock_reference(db, "sales_order", invoice.id, invoice.invoice_no)

        for qi, units in invoice_items_to_create:
            # One InvoiceItems row per physical unit consumed — same
            # convention as the normal barcode-less POS sale path, so every
            # unit stays traceable/restorable on approve/cancel/return.
            for unit in units:
                # The order is still waiting for approval (same rule as the normal order path): the units
                # are held, not sold; approving the order turns them into sold. The quote-item link is
                # dropped so a held unit can never be picked up again for another order of this quotation.
                unit.status = StockStatus.RESERVED
                unit.reserved_for_quote_item_id = None
                db.add(InvoiceItems(
                    invoice_id=invoice.id,
                    product_id=qi.product_id,
                    quantity=unit.quantity,  # 1 per serial unit, the taken qty for a lot
                    selling_price=qi.selling_price,
                    minimum_selling_price=qi.minimum_selling_price,
                    warrenty_month=qi.warrenty_month,
                    created_date=now,
                    sales_stock_id=unit.id,
                    barcode=unit.barcode,
                ))
            qi.converted_qty = (qi.converted_qty or 0) + sum(u.quantity for u in units)
            # Mark item as so_created regardless of partial or full qty
            qi.item_status = "so_created"

        # Recompute overall quote status
        self.recompute_quote_status(db, quote)
        db.commit()
        db.refresh(invoice)
        return invoice

    def cancel_quote_item(
        self,
        db: Session,
        quote_id: int,
        item_id: int,
        reason: Optional[str] = None,
        cancelled_by: Optional[int] = None,
    ) -> SalesQuote:
        """
        Cancel a single item on a quotation.
        Re-evaluates overall quote status after cancellation.
        """
        quote = (
            db.query(SalesQuote)
            .filter(SalesQuote.id == quote_id)
            .with_for_update()
            .first()
        )

        if not quote:
            raise HTTPException(status_code=404, detail=f"Quote {quote_id} not found")

        db.refresh(quote, attribute_names=["items"])
        item = next((i for i in quote.items if i.id == item_id), None)
        if not item:
            raise HTTPException(status_code=404, detail=f"Item {item_id} not found on quote {quote_id}")

        if item.item_status == "cancelled":
            raise HTTPException(status_code=400, detail="Item is already cancelled")
        if item.item_status in ("completed", "so_created"):
            raise HTTPException(status_code=400, detail="Cannot cancel an item that has already been converted to a Sales Order")

        item.item_status = "cancelled"
        if reason:
            item.remark = (item.remark or "") + f" [Cancelled: {reason}]"

        self.recompute_quote_status(db, quote)
        db.commit()
        db.refresh(quote)
        return quote

    def mark_items_procurement(
        self,
        db: Session,
        quote_id: int,
        item_ids: List[int],
    ) -> SalesQuote:
        """Mark selected quotation items as procurement (PO/ITN)"""
        quote = (
            db.query(SalesQuote)
            .filter(SalesQuote.id == quote_id)
            .with_for_update()
            .first()
        )

        if not quote:
            raise HTTPException(status_code=404, detail=f"Quote {quote_id} not found")

        db.refresh(quote, attribute_names=["items"])
        targets = [i for i in quote.items if i.id in set(item_ids)]
        if not targets:
            raise HTTPException(status_code=400, detail="No matching items found for this quote")

        for item in targets:
            # Only allow transitioning items that have not yet been procured/fulfilled
            if item.item_status not in ("pending", "procurement"):
                continue  # Protect po_created, mo_created, itn_created, so_created, completed, cancelled
            item.item_status = "procurement"

        self.recompute_quote_status(db, quote)
        db.commit()
        db.refresh(quote)
        return quote

    def mark_quote_items_itn_created_by_product(
        self,
        db: Session,
        quote_id: int,
        product_ids: List[int],
    ) -> None:
        """
        Called by the warehouse bulk-receive path when an ITN is fully received.
        Updates quote items in 'procurement' state (matched by product) to 'itn_created'.
        """
        from app.modules.sales.quotation_models import SalesQuoteItem
        if not product_ids:
            return
        matched = db.query(SalesQuoteItem).filter(
            SalesQuoteItem.quote_id == quote_id,
            SalesQuoteItem.product_id.in_(product_ids),
            SalesQuoteItem.item_status == "procurement",
        ).all()
        if not matched:
            return
        for qi in matched:
            qi.item_status = "itn_created"
            qi.stock_status = "in_stock"

        # Keep the quote header in sync — without this it can go stale after
        # a transfer completes (still showing e.g. 'approved' even though an
        # item has now progressed past pending).
        quote = db.query(SalesQuote).filter(SalesQuote.id == quote_id).first()
        if quote:
            db.refresh(quote, attribute_names=["items"])
            self.recompute_quote_status(db, quote)

    def mark_items_so_created(
        self,
        db: Session,
        quote_id: int,
        product_ids: List[int],
    ) -> SalesQuote:
        """
        Called after a Sales Order is successfully saved from the Sales page.
        Marks matching quote items as 'so_created' and recomputes header status.
        product_ids: the product IDs that were included in the SO.
        """
        quote = (
            db.query(SalesQuote)
            .filter(SalesQuote.id == quote_id)
            .with_for_update()
            .first()
        )
        if not quote:
            raise HTTPException(status_code=404, detail=f"Quote {quote_id} not found")
        db.refresh(quote, attribute_names=["items"])
        if not quote.approval or quote.status in (
            QuoteStatus.CREATED.value, QuoteStatus.PENDING_APPROVAL.value,
            QuoteStatus.REJECTED.value, QuoteStatus.EXPIRED.value,
            QuoteStatus.COMPLETED.value,
        ):
            raise HTTPException(
                status_code=400,
                detail=f"Only a quotation that was sent to the customer can be marked as SO created. Current status: '{quote.status}'",
            )
        product_set = set(product_ids)
        if not any(i.product_id in product_set for i in quote.items):
            raise HTTPException(status_code=400, detail="None of the given products are on this quotation")
        for item in quote.items:
            if item.product_id in product_set and item.item_status not in ("so_created", "cancelled", "completed"):
                item.item_status = "so_created"
                item.converted_qty = item.quantity  # fully converted
        self.recompute_quote_status(db, quote)
        db.commit()
        db.refresh(quote)
        return quote

    def convert_to_invoice(
        self,
        db: Session,
        quote_id: int,
        conversion_data: ConvertToInvoiceRequest,
        converted_by: Optional[int] = None
    ) -> Invoice:
        """Convert quote to invoice"""
        # Lock the quote row to prevent concurrent conversions
        quote = db.query(SalesQuote).filter(
            SalesQuote.id == quote_id
        ).with_for_update().first()
        
        if not quote:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Quote with ID {quote_id} not found"
            )
        db.refresh(quote, attribute_names=["items"])
        
        # Only a quotation that was sent to the customer can become a sales order.
        not_convertible = {
            QuoteStatus.COMPLETED.value,
            QuoteStatus.REJECTED.value,
            QuoteStatus.EXPIRED.value,
            QuoteStatus.CREATED.value,
            QuoteStatus.PENDING_APPROVAL.value,
            QuoteStatus.SO_CREATED.value,
        }
        if not quote.approval or quote.status in not_convertible:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Only a quotation that was sent to the customer can be converted to a sales order. Current status: '{quote.status}'"
            )
        
        # For quotations with estimates, verify all prices are exact
        if quote.is_estimate:
            for item in quote.items:
                if item.is_price_estimate:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Item '{item.product_id}' has estimate pricing. Please set exact prices before converting."
                    )
        
        # Validate stock availability before conversion
        stock_check = self.check_stock_availability(db, quote_id)
        if not stock_check["all_sufficient"]:
            insufficient = [
                f"{i['product_name'] or i['product_id']} (need {i['requested_quantity']}, have {i['available_quantity']})"
                for i in stock_check["items"] if not i["is_sufficient"]
            ]
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Insufficient stock for: {', '.join(insufficient)}"
            )
        
        # ── Validate branch is still active at conversion time ──
        from app.common.branch_validation import validate_branch_is_active
        validate_branch_is_active(db, quote.branch_code)

        self._require_active_customer(db, quote, "converting the quotation to an invoice")

        # SAL-04: the order is created through SalesService.create_invoice, so a converted quotation gets exactly
        # the same payment (tender must cover the total), credit (limit, hours, eligibility, approval queue),
        # stock, numbering and GL rules as an order entered on the sales page.
        open_items = []
        for quote_item in quote.items:
            if quote_item.item_status in ("cancelled", "so_created"):
                continue
            if Decimal(str(quote_item.selling_price or 0)) < Decimal("0.01"):
                # M2: a sales order never gives stock away; quotes may carry a zero / estimated price, orders may not
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Item '{quote_item.product_id}' has no selling price. Set a price before converting the quotation to an order.",
                )
            remaining = quote_item.quantity - (quote_item.converted_qty or 0)
            if remaining > 0:
                open_items.append((quote_item, remaining))
        if not open_items:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This quotation has no open items left to convert."
            )

        from app.modules.sales import schemas as sales_schemas
        from app.modules.sales.service import SalesService

        tax_mode = getattr(quote, "tax_mode", "none") or "none"
        tax_rate = Decimal(str(quote.tax_rate or 0)) if tax_mode in ("inclusive", "exclusive") else Decimal("0")
        disc_type = getattr(quote, "discount_type", "none") or "none"
        disc_value = float(quote.discount_percentage or 0)
        invoice_request = sales_schemas.InvoiceCreate(
            branch_code=quote.branch_code,
            customer_id=quote.customer_id,
            sale_rep_id=converted_by or 1,  # create_invoice books the acting user as the rep
            payment_method=conversion_data.payment_method,
            cash_amount=conversion_data.cash_amount,
            card_visa_amount=conversion_data.card_visa_amount,
            card_mastercard_amount=conversion_data.card_mastercard_amount,
            card_amex_amount=conversion_data.card_amex_amount,
            cheque_amount=conversion_data.cheque_amount,
            cheque_date=conversion_data.cheque_date,
            cheque_number=conversion_data.cheque_number,
            cheque_bank=conversion_data.cheque_bank,
            card_ref_number=conversion_data.card_ref_number,
            card_holder_name=conversion_data.card_holder_name,
            bank_transfer_amount=conversion_data.bank_transfer_amount,
            bank_transfer_ref=conversion_data.bank_transfer_ref,
            bank_name=conversion_data.bank_name,
            payment_adjustments=max(float(conversion_data.payment_adjustments or 0), 0),
            remarks=conversion_data.remarks or quote.remarks,
            special=bool(quote.special),
            source_quote_id=quote.id,
            source_quote_type=quote.quote_type,
            is_tax_invoice=(tax_mode == "inclusive" and tax_rate > 0),
            tax_rate=float(tax_rate),
            discount_percent=disc_value if disc_type == "percentage" else 0,
            discount_amount=disc_value if disc_type == "fixed" else 0,
            items=[
                sales_schemas.InvoiceItemCreate(
                    product_id=qi.product_id,
                    quantity=qty,
                    selling_price=float(qi.selling_price),
                    minimum_selling_price=float(qi.minimum_selling_price or 0),
                    warrenty_month=str(qi.warrenty_month or "0"),
                    discount_percent=float(qi.discount_percentage or 0),
                    price_tier_id=getattr(qi, "price_tier_id", None),
                )
                for qi, qty in open_items
            ],
        )

        # Mark the items converted in the same transaction create_invoice commits, so a second conversion
        # started after that commit finds nothing left to convert.
        snapshot = [(qi, qi.converted_qty, qi.item_status) for qi, _ in open_items]
        quote_before = (quote.status, quote.converted_at, quote.converted_by, quote.conversion_date)
        for qi, qty in open_items:
            qi.converted_qty = (qi.converted_qty or 0) + qty
            qi.item_status = "so_created"
        self.recompute_quote_status(db, quote)
        now = tz.now()
        quote.converted_at = now
        quote.converted_by = converted_by
        quote.conversion_date = now

        try:
            invoice = SalesService().create_invoice(db, invoice_request, converted_by)
        except Exception:
            # the order was refused: the quotation stays exactly as it was
            for qi, converted_qty, item_status in snapshot:
                qi.converted_qty, qi.item_status = converted_qty, item_status
            quote.status, quote.converted_at, quote.converted_by, quote.conversion_date = quote_before
            raise

        quote = db.query(SalesQuote).filter(SalesQuote.id == quote_id).first()
        quote.converted_to_invoice_id = invoice.id
        # quotes.sale_rep_id is an employees.id; the order keeps the quotation's rep (mapped to the user)
        db.query(Invoice).filter(Invoice.id == invoice.id).update(
            {Invoice.sale_rep_id: self._rep_user_id(db, quote)}, synchronize_session="fetch"
        )
        from app.common.audit import log_audit
        log_audit(
            db,
            user_id=converted_by or 0,
            action="convert",
            entity_type="quotation",
            entity_id=quote.id,
            changes={"invoice_id": invoice.id, "invoice_no": getattr(invoice, "invoice_no", None)},
        )
        db.commit()
        db.refresh(invoice)
        return invoice
    

    # ==================== Helper Methods ====================
    
    def _cancel_pending_approval(self, db: Session, quote: SalesQuote, user_id: Optional[int], remark: str) -> None:
        """If the quote still has a pending approval request, close it so it stops showing in approval lists."""
        if not quote.approval_id:
            return
        from app.modules.common.models import Approvals
        row = db.query(Approvals).filter(Approvals.id == quote.approval_id).with_for_update().first()
        if row and row.status == ApprovalStatus.PENDING:
            row.status = ApprovalStatus.CANCELLED
            row.status_changed_by = user_id
            row.remark = (remark or "Quotation withdrawn")[:255]

    def _check_discount(self, quote: SalesQuote) -> None:
        """A fixed quote-level discount cannot exceed the value of the lines."""
        if (getattr(quote, "discount_type", "none") or "none") != "fixed":
            return
        subtotal = sum(
            float(i.selling_price) * i.quantity * (1 - float(i.discount_percentage or 0) / 100)
            for i in quote.items
        )
        if (quote.discount_percentage or 0) > round(subtotal, 2):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A fixed discount cannot be larger than the quotation total",
            )

    def _create_quote_item(self, item_data: SalesQuoteItemCreate, created_date: datetime,
                           unit_cost: Optional[Decimal] = None) -> SalesQuoteItem:
        """Create a quote item from schema"""
        item = SalesQuoteItem(
            product_id=item_data.product_id,
            quantity=item_data.quantity,
            selling_price=item_data.selling_price,
            minimum_selling_price=item_data.minimum_selling_price,
            unit_cost=unit_cost,
            warrenty_month=item_data.warrenty_month,
            created_date=created_date,
            is_price_estimate=item_data.is_price_estimate or False,
            description=item_data.description,
            remark=item_data.remark,
            discount_percentage=item_data.discount_percent,
            price_tier_id=item_data.price_tier_id
        )
        
        return item
    
    def _calculate_item_total(self, item: SalesQuoteItem) -> None:
        """Calculate line total for an item"""
        base_total = Decimal(str(item.selling_price)) * item.quantity
        
        # Apply discount
        if item.discount_percentage > 0:
            discount = base_total * (Decimal(str(item.discount_percentage)) / 100)
            base_total -= discount
        
        # Apply tax
        # if item.tax_rate > 0:
        #     tax = base_total * (Decimal(str(item.tax_rate)) / 100)
        #     base_total += tax
        
        # item.line_total = float(base_total)
        return base_total
    
    def _calculate_quote_totals(self, quote: SalesQuote) -> None:
        """Calculate quote totals from items"""
        total = Decimal('0')
        
        for item in quote.items:
            # Calculate item total: quantity * selling_price
            item_total = Decimal(str(item.selling_price)) * item.quantity
            
            # Apply discount
            if item.discount_percentage > 0:
                discount = item_total * (Decimal(str(item.discount_percentage)) / 100)
                item_total -= discount
                
                
            # Validate minimum price
            if item.minimum_selling_price > 0 and item.selling_price < item.minimum_selling_price:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Selling price {item.selling_price} cannot be less than minimum price {item.minimum_selling_price} for product {item.product_id}"
                )

            total += item_total

        # Header discount (percentage of, or fixed amount off, the line total),
        # bounded so the total can never go negative.
        disc_type = (getattr(quote, 'discount_type', 'none') or 'none')
        disc_value = Decimal(str(getattr(quote, 'discount_percentage', 0) or 0))
        if disc_value > 0 and total > 0:
            if disc_type == 'percentage':
                header_discount = total * min(disc_value, Decimal('100')) / 100
            elif disc_type == 'fixed':
                header_discount = min(disc_value, total)
            else:
                header_discount = Decimal('0')
            total -= money(header_discount)
            if total < 0:
                total = Decimal('0')

        quote.total_amount = float(total)

        # Apply quote-level tax if exclusive (adds to total)
        tax_mode = getattr(quote, 'tax_mode', 'none') or 'none'
        tax_rate = Decimal(str(getattr(quote, 'tax_rate', 0) or 0))
        if tax_mode == 'exclusive' and tax_rate > 0:
            quote.total_amount = float(total * (1 + tax_rate / 100))

    def _is_valid_status_transition(self, current: str, new: str) -> bool:
        """Created -> sent -> confirmed / rejected; created or sent -> expired. Older statuses (approved,
        partially processed...) can move forward but not back to created."""
        if current in (QuoteStatus.COMPLETED.value, QuoteStatus.REJECTED.value, QuoteStatus.CONFIRMED.value,
                       QuoteStatus.EXPIRED.value):
            return False
        return new != QuoteStatus.CREATED.value

    # ==================== Stock Availability ====================
    
    def check_stock_availability(self, db: Session, quote_id: int, update_items: bool = True) -> dict:
        """Check stock availability for all items in a quote and optionally update item stock_status"""
        from app.modules.inventory.models import SalesStock
        from app.modules.inventory.item_stock import stock_key_filter
        from sqlalchemy import func
        
        quote = self.repository.get_by_id_with_items(db, quote_id)
        if not quote:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Quote with ID {quote_id} not found"
            )
        
        items_availability = []
        all_sufficient = True
        
        for item in quote.items:
            # converted_qty is bumped the moment a PO or ITN is *created* for
            # this line (see PurchasingOrderService._fulfill_quote_items /
            # mark_quote_items_itn_created_by_product) — long before any GRN
            # or transfer actually lands physical stock. Treating that as
            # "already covered" here would zero out remaining_qty and make
            # is_sufficient (0 >= 0) true, wrongly reporting an unreceived
            # item as in_stock. Only a genuine SO conversion should reduce
            # the physical quantity still needed.
            if item.item_status in ("po_created", "mo_created", "itn_created"):
                remaining_qty = item.quantity
            else:
                remaining_qty = item.quantity - (item.converted_qty or 0)
            if remaining_qty < 0:
                remaining_qty = 0

            # Count available stock for this product grouped by branch
            branch_counts = db.query(
                SalesStock.branch_code,
                func.coalesce(func.sum(SalesStock.quantity), 0)
            ).filter(
                stock_key_filter(db, item.product_id),
                SalesStock.status == 'available',
                SalesStock.is_active == True
            ).group_by(SalesStock.branch_code).all()

            branch_qtys = {branch: qty for branch, qty in branch_counts}
            # Units already reserved for this very line (e.g. procured stock that was
            # received and reserved for the quotation) are covered — they must not make
            # the line look short and offer a transfer from another branch.
            reserved_for_item = db.query(func.coalesce(func.sum(SalesStock.quantity), 0)).filter(
                SalesStock.reserved_for_quote_item_id == item.id,
                SalesStock.status == 'reserved',
                SalesStock.is_active == True,
            ).scalar() or 0
            current_branch_available = branch_qtys.get(quote.branch_code, 0) + reserved_for_item

            other_branches = [
                {"branch_code": branch, "available_quantity": qty}
                for branch, qty in branch_qtys.items()
                if branch != quote.branch_code and qty > 0
            ]

            is_sufficient = current_branch_available >= remaining_qty
            if not is_sufficient:
                all_sufficient = False
            
            # Update item stock_status if requested
            if update_items:
                # Quotations only lead to a PO or an SO — transfers (ITN) are raised from the ITN page.
                item.stock_status = 'in_stock' if is_sufficient else 'needs_procurement'
            
            # Get product name
            from app.modules.products.models import Product
            product = db.query(Product).filter(Product.id == item.product_id).first()
            product_name = product.name if product else None
            
            items_availability.append({
                "product_id": item.product_id,
                "product_name": product_name,
                "requested_quantity": remaining_qty,
                "available_quantity": current_branch_available,
                "current_branch_available": current_branch_available,
                "is_sufficient": is_sufficient,
                "other_branches": other_branches,
                "stock_status": 'in_stock' if is_sufficient else 'needs_procurement',
                # Partial availability: only the shortfall needs to be
                # purchased, not the full requested quantity — e.g. customer
                # wants 100, 40 are already in stock, so only 60 to purchase.
                "to_purchase_quantity": max(remaining_qty - current_branch_available, 0),
            })
        
        if update_items:
            db.commit()
        
        return {
            "quote_id": quote_id,
            "branch_code": quote.branch_code,
            "items": items_availability,
            "all_sufficient": all_sufficient
        }

    def get_procurement_summary(self, db: Session, quote_id: int) -> dict:
        """
        Full procurement/reservation traceability for a quote's items:
        required vs. ordered (PO'd) vs. received (GRN'd) vs. reserved
        (committed sales_stock units) vs. available (product/branch stock
        not committed to anyone) vs. outstanding (still owed by suppliers).
        """
        from app.modules.inventory.models import SalesStock
        from app.modules.inventory.item_stock import stock_key_filter
        from app.modules.purchasing.models import PurchasingOrderItems, GoodReceivedItems
        from app.modules.products.models import Product
        from app.common.enums import StockStatus

        quote = self.repository.get_by_id_with_items(db, quote_id)
        if not quote:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Quote with ID {quote_id} not found"
            )

        items_out = []
        for item in quote.items:
            product = db.query(Product).filter(Product.id == item.product_id).first()

            ordered_qty = db.query(func.coalesce(func.sum(PurchasingOrderItems.quantity), 0)).filter(
                PurchasingOrderItems.quote_item_id == item.id
            ).scalar() or 0

            received_qty = (
                db.query(func.coalesce(func.sum(GoodReceivedItems.quantity), 0))
                .join(PurchasingOrderItems, GoodReceivedItems.purchasing_order_items_id == PurchasingOrderItems.id)
                .filter(
                    PurchasingOrderItems.quote_item_id == item.id,
                    GoodReceivedItems.active == True,
                )
                .scalar() or 0
            )

            reserved_qty = db.query(func.coalesce(func.sum(SalesStock.quantity), 0)).filter(
                SalesStock.reserved_for_quote_item_id == item.id,
                SalesStock.status == StockStatus.RESERVED,
                SalesStock.is_active == True,
            ).scalar() or 0

            stock_key = stock_key_filter(db, item.product_id)
            on_hand_qty = db.query(func.coalesce(func.sum(SalesStock.quantity), 0)).filter(
                stock_key,
                SalesStock.branch_code == quote.branch_code,
                SalesStock.status.in_([StockStatus.AVAILABLE, StockStatus.RESERVED]),
                SalesStock.is_active == True,
            ).scalar() or 0

            available_qty = db.query(func.coalesce(func.sum(SalesStock.quantity), 0)).filter(
                stock_key,
                SalesStock.branch_code == quote.branch_code,
                SalesStock.status == StockStatus.AVAILABLE,
                SalesStock.is_active == True,
            ).scalar() or 0

            outstanding_qty = max(ordered_qty - received_qty, 0)
            required_qty = max(item.quantity - (item.converted_qty or 0), 0)
            # Partial availability rule: what's already in stock (and what's
            # already on order) reduces how much more actually needs buying.
            to_purchase_qty = max(required_qty - available_qty - outstanding_qty, 0)

            items_out.append({
                "item_id": item.id,
                "product_id": item.product_id,
                "product_name": product.name if product else None,
                "required_quantity": required_qty,
                "ordered_quantity": int(ordered_qty),
                "received_quantity": int(received_qty),
                "reserved_quantity": int(reserved_qty),
                "on_hand_quantity": int(on_hand_qty),
                "available_quantity": int(available_qty),
                "outstanding_quantity": int(outstanding_qty),
                "to_purchase_quantity": int(to_purchase_qty),
            })

        return {
            "quote_id": quote_id,
            "branch_code": quote.branch_code,
            "items": items_out,
        }
    
    # ==================== Create PO from Quotation ====================
    
    # ==================== Expiry Management ====================
    
    def mark_expired_quotes(self, db: Session) -> int:
        """Mark every quotation past its expiry date as expired"""
        expired_quotes = self.repository.get_expired_quotes(db)
        for quote in expired_quotes:
            self._mark_expired(db, quote)
        if expired_quotes:
            db.commit()
        return len(expired_quotes)

    def _mark_expired(self, db: Session, quote: SalesQuote) -> None:
        from app.common.audit import log_audit

        quote.status = QuoteStatus.EXPIRED.value
        self._cancel_pending_approval(db, quote, None, "Quotation expired")
        log_audit(db, user_id=0, action="status_change", entity_type="quotation", entity_id=quote.id,
                  changes={"status": quote.status})

    def _expire_if_due(self, db: Session, quote: SalesQuote) -> None:
        if quote.is_due_to_expire(tz.today()):
            self._mark_expired(db, quote)
            db.commit()
            db.refresh(quote)

    def _refuse_if_expired(self, db: Session, quote: SalesQuote) -> None:
        """An expired quotation can't be sent, confirmed or ordered from."""
        self._expire_if_due(db, quote)
        if quote.status == QuoteStatus.EXPIRED.value:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=quote.expired_message())
    
    def get_expiring_soon(self, db: Session, days: int = 7) -> List[SalesQuote]:
        """Get quotes expiring within given days"""
        return self.repository.get_expiring_quotes(db, days)


# Singleton instance
sales_quote_service = SalesQuoteService()
