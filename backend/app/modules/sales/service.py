from sqlalchemy.orm import Session
from sqlalchemy import func, text
from fastapi import HTTPException, status
import logging
from app.modules.sales import repository, schemas
from app.modules.sales.models import Invoice, InvoiceItems, InvoiceItemsBarcode, SaleReturn, SaleReturnItems
from app.modules.inventory.models import SalesStock
from app.modules.finance.models import ChequePayments, CardPayments, BankDeposits
from app.modules.finance.gl_posting_service import record_gl_commit_failure
from app.modules.customers.credit_service import CustomerCreditService
from app.modules.common.approval_service import approval_service, ApprovalType, ApprovalStatus
from app.core.concurrency import next_document_number
from app.core import timezone as tz
from app.modules.inventory.lots import FEFO_ORDER, find_grn_item, split_lot, take_units, units_in
from app.modules.inventory.ledger import set_stock_reference
from app.modules.inventory.item_stock import stock_key_filter
from app.common.audit import log_audit, diff_changes
from app.common.enums import DocumentStatus, PaymentStatus, StockStatus
from decimal import Decimal, ROUND_HALF_UP
from app.core.money import money, line_amounts

# M7: an order may not be worth more than this (fits every column that stores a total, e.g. cashbook numeric(15,2))
MAX_ORDER_TOTAL = Decimal("100000000000.00")


def _assert_order_value(order_value: Decimal) -> None:
    """M2/M7: the value of an order (after discounts and tax, before vouchers / credit notes / advances) must be a
    positive amount that fits the books. A zero-value order gives stock away; it is only ever settled by tenders."""
    if order_value <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The order total must be greater than zero. Check the prices and discounts.",
        )
    if order_value > MAX_ORDER_TOTAL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"The order total (Rs. {order_value:,.2f}) exceeds the maximum allowed per order (Rs. {MAX_ORDER_TOTAL:,.2f}).",
        )
from datetime import datetime, date, timedelta
from dateutil.relativedelta import relativedelta
from typing import List, Optional

logger = logging.getLogger(__name__)

# Initialize credit service
customer_credit_service = CustomerCreditService()

# L1: half of the smallest currency unit; any larger gap between tenders and payable is refused (short) or
# returned as change (cash over-tender), never absorbed.
PAYMENT_EPSILON = Decimal("0.005")

def _lock_stock_rows(db: Session, items) -> None:
    """Lock every SalesStock row the given invoice items touch in ascending id order.

    One batched query in a fixed order, so concurrent multi-line operations on
    overlapping stock cannot deadlock; later per-row locks become no-ops.
    """
    stock_ids = sorted({i.sales_stock_id for i in items if getattr(i, "sales_stock_id", None)})
    if stock_ids:
        (
            db.query(SalesStock.id)
            .filter(SalesStock.id.in_(stock_ids))
            .order_by(SalesStock.id)
            .with_for_update()
            .all()
        )


class SalesService:
    def _get_next_invoice_number(self, db: Session, branch_code: str = None) -> str:
        """Generate next Invoice number: INV-BranchCode-YYXXXXXX with advisory lock"""
        year_yy = str(tz.year())[-2:]
        branch_code = branch_code or "HQ"
        prefix = f"INV-{branch_code}-{year_yy}"
        return next_document_number(db, Invoice.invoice_no, prefix)
    
    def _get_next_sale_return_number(self, db: Session, branch_code: str = None) -> str:
        """Generate next Sale Return number: SRN-BranchCode-YYXXXXXX with advisory lock"""
        year_yy = str(tz.year())[-2:]
        
        # Extract branch code with default
        branch_code = branch_code or "HQ"
        
        prefix = f"SRN-{branch_code}-{year_yy}"
        return next_document_number(db, SaleReturn.sale_return_no, prefix)
    
    def get_all_invoices(self, db: Session, skip: int = 0, limit: int = 100, branch_codes: Optional[List[str]] = None):
        return repository.sales_repository.get_all(db, skip, limit, branch_codes)
    
    def get_all_invoices_with_items(self, db: Session, skip: int = 0, limit: int = 100, branch_codes: Optional[List[str]] = None):
        """Get invoices with items eagerly loaded"""
        return repository.sales_repository.get_all_with_items(db, skip, limit, branch_codes)
    
    def search_invoices(self, db: Session, query: str, skip: int = 0, limit: int = 100, branch_codes: Optional[List[str]] = None):
        return repository.sales_repository.search(db, query, skip, limit, branch_codes)
    
    def get_invoice(self, db: Session, invoice_id: int):
        invoice = repository.sales_repository.get_by_id(db, invoice_id)
        if not invoice:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Invoice not found"
            )
        return invoice
    
    def get_pending_approval(self, db: Session, skip: int = 0, limit: int = 100, branch_codes: Optional[List[str]] = None):
        """Get invoices pending approval - server-side filtered"""
        return repository.sales_repository.get_pending_approval(db, skip, limit, branch_codes)
    
    def get_by_customer(self, db: Session, customer_id: int, skip: int = 0, limit: int = 100, branch_codes: Optional[List[str]] = None):
        """Get invoices for a specific customer"""
        return repository.sales_repository.get_by_customer(db, customer_id, skip, limit, branch_codes)
    
    def get_recent_by_customer(self, db: Session, customer_id: int, limit: int = 5, branch_codes: Optional[List[str]] = None):
        """Get most recent invoices for a customer from allowed branches"""
        return repository.sales_repository.get_recent_by_customer(db, customer_id, limit, branch_codes)
    
    def get_returns_by_invoice(self, db: Session, invoice_id: int, skip: int = 0, limit: int = 100):
        """Get sale returns for a specific invoice"""
        return repository.sales_repository.get_returns_by_invoice(db, invoice_id, skip, limit)
    
    def get_all_sale_returns(self, db: Session, skip: int = 0, limit: int = 100, branch_codes: Optional[List[str]] = None):
        """Get all sale returns with invoice_no populated"""
        returns = repository.sales_repository.get_all_sale_returns(db, skip, limit, branch_codes)
        for ret in returns:
            if ret.invoice and hasattr(ret.invoice, 'invoice_no'):
                ret.invoice_no = ret.invoice.invoice_no
        return returns
    
    def get_paginated_invoices(
        self, 
        db: Session, 
        page: int = 1, 
        page_size: int = 50,
        search: Optional[str] = None,
        branch_code: Optional[str] = None,
        status: Optional[str] = None,
        sort_by: str = "created_date",
        sort_desc: bool = True,
        user_branches: Optional[List[str]] = None
    ):
        """
        Get paginated invoices with server-side filtering and sorting.
        Optimized for load balancing - avoids fetching all data.
        """
        from sqlalchemy import or_, desc, asc
        
        # Base query with eager loading for creator and approvals
        query = db.query(Invoice).options(*repository._invoice_eager_options())
        
        # Apply branch access filter
        if user_branches:
            query = query.filter(Invoice.branch_code.in_(user_branches))
        
        # Apply additional branch filter
        if branch_code:
            query = query.filter(Invoice.branch_code == branch_code)
        
        # Apply status filter
        if status:
            if status == "pending":
                query = query.filter(Invoice.approval == False, Invoice.approval_status.in_([DocumentStatus.PENDING, None]))
            elif status == "approved":
                query = query.filter(Invoice.approval == True)
            elif status == "completed":
                query = query.filter(Invoice.approval_status == DocumentStatus.COMPLETED)
            elif status == "cancelled":
                query = query.filter(Invoice.approval_status == DocumentStatus.CANCELLED)
        
        # Apply search filter (invoice number or customer name; wildcards in the text are literal)
        if search:
            from app.modules.customers.models import Customer as _Cust
            term = "%" + search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            query = query.filter(
                or_(
                    Invoice.invoice_no.ilike(term, escape="\\"),
                    Invoice.customer_id.in_(db.query(_Cust.id).filter(_Cust.customer_name.ilike(term, escape="\\"))),
                )
            )
        
        # Get total count efficiently (subquery instead of full table scan)
        from app.common.pagination import fast_count
        total = fast_count(query)
        
        # Apply sorting
        sort_column = getattr(Invoice, sort_by, None) if sort_by in ("created_date", "invoice_no", "branch_code", "approval_status", "payment_status", "grand_total", "subtotal", "paid_amount", "balance_due", "id") else None
        if sort_column is None:
            sort_column = Invoice.created_date
        if sort_desc:
            query = query.order_by(desc(sort_column), desc(Invoice.id))
        else:
            query = query.order_by(asc(sort_column), asc(Invoice.id))
        
        # Apply pagination
        offset = (page - 1) * page_size
        items = query.offset(offset).limit(page_size).all()
        
        # Calculate total pages
        total_pages = (total + page_size - 1) // page_size
        
        # Convert SQLAlchemy models to Pydantic schemas
        from . import schemas
        items_schemas = [schemas.Invoice.model_validate(item) for item in items]
        
        return {
            "items": items_schemas,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        }
    
    def get_paginated_sale_returns(
        self, 
        db: Session, 
        page: int = 1, 
        page_size: int = 50,
        search: Optional[str] = None,
        branch_code: Optional[str] = None,
        status: Optional[str] = None,
        sort_by: str = "added_date",
        sort_desc: bool = True,
        user_branches: Optional[List[str]] = None
    ):
        """
        Get paginated sale returns with server-side filtering and sorting.
        Optimized for load balancing - avoids fetching all data.
        """
        from sqlalchemy import or_, desc, asc
        
        # Base query
        query = db.query(SaleReturn)
        
        # Apply branch access filter
        if user_branches:
            query = query.filter(SaleReturn.branch_code.in_(user_branches))
        
        # Apply additional branch filter
        if branch_code:
            query = query.filter(SaleReturn.branch_code == branch_code)
        
        # Apply status filter
        if status:
            query = query.filter(SaleReturn.status == status)
        
        # Apply search filter
        if search:
            search_term = f"%{search}%"
            query = query.filter(
                or_(
                    SaleReturn.sale_return_no.ilike(search_term),
                    SaleReturn.invoice_id.in_(
                        db.query(Invoice.id).filter(Invoice.invoice_no.ilike(search_term))
                    ),
                )
            )
        
        # Get total count efficiently (subquery instead of full table scan)
        from app.common.pagination import fast_count
        total = fast_count(query)
        
        # Apply sorting
        sort_column = (
            SaleReturn.__table__.c[sort_by]
            if sort_by in SaleReturn.__table__.c
            else SaleReturn.added_date
        )
        if sort_desc:
            query = query.order_by(desc(sort_column))
        else:
            query = query.order_by(asc(sort_column))
        
        # Apply pagination
        offset = (page - 1) * page_size
        items = query.offset(offset).limit(page_size).all()
        
        # Calculate total pages
        total_pages = (total + page_size - 1) // page_size
        
        # Convert SQLAlchemy models to Pydantic schemas
        from . import schemas
        items_schemas = [schemas.SaleReturn.model_validate(item) for item in items]
        
        return {
            "items": items_schemas,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        }
    
    def get_sales_statistics(self, db: Session, branch_codes: Optional[List[str]] = None):
        """Get sales statistics for dashboard — enhanced with daily trends, customer insights & status breakdown"""
        today = tz.today()
        current_month_start = today.replace(day=1)
        last_month_start = (today - relativedelta(months=1)).replace(day=1)
        last_month_end = current_month_start - relativedelta(days=1)
        
        # Base query with branch filtering
        from app.modules.sales.sales_metrics import counted_invoice_filters, net_sales_expr, net_sales_join

        # Only real sales (approved/completed, not cancelled) are counted;
        # pending/cancelled orders are reported separately below.
        def base_query():
            q = db.query(Invoice).filter(*counted_invoice_filters())
            if branch_codes:
                q = q.filter(Invoice.branch_code.in_(branch_codes))
            return q

        # Value = document grand_total net of processed returns (not the sum of
        # tender columns, which ignores vouchers / credit notes / returns).
        # Returns are pre-aggregated per invoice and LEFT JOINed once instead of
        # running a correlated subquery for every invoice row.
        returns_sq = net_sales_join()
        invoice_total_expr = Invoice.grand_total - func.coalesce(returns_sq.c.refund, 0)

        def scoped(q):
            q = q.select_from(Invoice).outerjoin(returns_sq, returns_sq.c.invoice_id == Invoice.id)
            q = q.filter(*counted_invoice_filters())
            if branch_codes:
                q = q.filter(Invoice.branch_code.in_(branch_codes))
            return q

        # ── One pass over all counted invoices: totals + payment breakdown ──
        totals = scoped(db.query(
            func.count(Invoice.id).label("cnt"),
            func.coalesce(func.sum(invoice_total_expr), 0).label("rev"),
            func.coalesce(func.sum(Invoice.cash_amount), 0).label("cash"),
            func.coalesce(func.sum(Invoice.card_visa_amount + Invoice.card_mastercard_amount + Invoice.card_amex_amount), 0).label("card"),
            func.coalesce(func.sum(Invoice.cheque_amount), 0).label("cheque"),
            func.coalesce(func.sum(Invoice.bank_transfer_amount), 0).label("bank_transfer"),
            func.coalesce(func.sum(Invoice.credit_amount), 0).label("credit"),
        )).one()
        total_invoices = totals.cnt or 0
        total_revenue = totals.rev or 0
        payment_breakdown = totals

        # ── One grouped query for everything date-bucketed (last 6 months) ──
        window_start = (today - relativedelta(months=5)).replace(day=1)
        window_start = min(window_start, last_month_start)
        per_day = {
            r.created_date: (r.cnt, r.rev)
            for r in scoped(db.query(
                Invoice.created_date.label("created_date"),
                func.count(Invoice.id).label("cnt"),
                func.coalesce(func.sum(invoice_total_expr), 0).label("rev"),
            )).filter(Invoice.created_date >= window_start).group_by(Invoice.created_date).all()
        }

        def window_sum(start, end):
            cnt, rev = 0, 0
            for d, (c, r) in per_day.items():
                if start <= d <= end:
                    cnt += c
                    rev += r or 0
            return cnt, rev

        current_month_invoices, current_month_revenue = window_sum(current_month_start, today)
        last_month_invoices, last_month_revenue = window_sum(last_month_start, last_month_end)
        today_orders, today_revenue = window_sum(today, today)

        # Real pending only: awaiting approval (not cancelled, not counted sales)
        pending_q = db.query(Invoice).filter(
            Invoice.status == True,
            Invoice.approval_status == "pending_approval",
        )
        if branch_codes:
            pending_q = pending_q.filter(Invoice.branch_code.in_(branch_codes))
        pending_approval = pending_q.with_entities(func.count(Invoice.id)).scalar() or 0
        approved = total_invoices

        # Sale returns (with branch filtering)
        returns_query = db.query(SaleReturn)
        if branch_codes:
            returns_query = returns_query.filter(SaleReturn.branch_code.in_(branch_codes))
        sale_returns_count = returns_query.with_entities(func.count(SaleReturn.id)).scalar() or 0

        # ── Average order value ───────────────────────────────────────
        avg_order_value = float(total_revenue) / total_invoices if total_invoices > 0 else 0

        # ── Daily sales – last 7 days ────────────────────────────────
        daily_sales = []
        for i in range(6, -1, -1):
            d = today - timedelta(days=i)
            day_cnt, day_rev = window_sum(d, d)
            daily_sales.append({
                "date": d.strftime("%b %d"),
                "revenue": float(day_rev),
                "orders": day_cnt,
            })

        # ── Monthly sales – last 6 months ────────────────────────────
        monthly_sales = []
        for i in range(5, -1, -1):
            m_start = (today - relativedelta(months=i)).replace(day=1)
            if i == 0:
                m_end = today
            else:
                m_end = (today - relativedelta(months=i - 1)).replace(day=1) - timedelta(days=1)
            m_cnt, m_rev = window_sum(m_start, m_end)
            monthly_sales.append({
                "month": m_start.strftime("%b"),
                "revenue": float(m_rev),
                "orders": m_cnt,
            })

        # ── Top 5 customers by revenue ────────────────────────────────
        from app.modules.customers.models import Customer
        top_customers_raw = (
            scoped(db.query(
                Customer.customer_name,
                func.count(Invoice.id).label("order_count"),
                func.sum(invoice_total_expr).label("total_spent"),
            ))
            .join(Customer, Invoice.customer_id == Customer.id)
            .group_by(Customer.id, Customer.customer_name)
            .order_by(func.sum(invoice_total_expr).desc())
            .limit(5)
            .all()
        )
        top_customers = [
            {
                "name": c.customer_name or "Unknown",
                "orders": c.order_count,
                "revenue": float(c.total_spent or 0),
            }
            for c in top_customers_raw
        ]

        # ── Order status breakdown ────────────────────────────────────
        status_breakdown = {
            "approved": approved,
            "pending": pending_approval,
            "total": total_invoices,
        }

        # ── Top 5 & Recent 5 invoices ─────────────────────────────────
        top_invoices_raw = (
            scoped(db.query(Invoice)).order_by(invoice_total_expr.desc()).limit(5).all()
        )
        recent_invoices_raw = base_query().order_by(Invoice.created_date.desc()).limit(5).all()
        
        def invoice_to_dict(inv):
            total = inv.grand_total
            return {
                "id": inv.id,
                "invoice_no": inv.invoice_no,
                "created_date": inv.created_date.isoformat() if inv.created_date else None,
                "total": float(total),
                "approval": inv.approval,
            }
        
        return {
            "total_orders": total_invoices,
            "current_month_orders": current_month_invoices,
            "last_month_orders": last_month_invoices,
            "total_revenue": float(total_revenue),
            "current_month_revenue": float(current_month_revenue),
            "last_month_revenue": float(last_month_revenue),
            "today_revenue": float(today_revenue),
            "today_orders": today_orders,
            "avg_order_value": round(avg_order_value, 2),
            "pending_approval": pending_approval,
            "approved": approved,
            "sale_returns_count": sale_returns_count,
            "payment_breakdown": {
                "cash": float(payment_breakdown.cash) if payment_breakdown else 0,
                "card": float(payment_breakdown.card) if payment_breakdown else 0,
                "cheque": float(payment_breakdown.cheque) if payment_breakdown else 0,
                "bank_transfer": float(payment_breakdown.bank_transfer) if payment_breakdown else 0,
                "credit": float(payment_breakdown.credit) if payment_breakdown else 0,
            },
            "daily_sales": daily_sales,
            "monthly_sales": monthly_sales,
            "top_customers": top_customers,
            "status_breakdown": status_breakdown,
            "top_invoices": [invoice_to_dict(inv) for inv in top_invoices_raw],
            "recent_invoices": [invoice_to_dict(inv) for inv in recent_invoices_raw],
        }
    
    def get_available_products_from_stock(self, db: Session, branch_codes: Optional[List[str]] = None):
        """Products that have available items in sales stock, with the available quantity.
        Limited to the caller's branches when ``branch_codes`` is given. Stock is
        counted through the product's item: every product linked to an item shows
        that item's available quantity (unlinked products count their own rows)."""
        from sqlalchemy import case
        from app.modules.products.models import Product

        base = [SalesStock.status == StockStatus.AVAILABLE, SalesStock.is_active == True]  # noqa: E712
        if branch_codes:
            base.append(SalesStock.branch_code.in_(branch_codes))
        qty = func.coalesce(func.sum(SalesStock.quantity), 0)
        by_item = (
            db.query(SalesStock.material_id.label("key"), qty.label("qty"))
            .filter(SalesStock.material_id.isnot(None), *base)
            .group_by(SalesStock.material_id)
            .subquery()
        )
        by_product = (
            db.query(SalesStock.product_id.label("key"), qty.label("qty"))
            .filter(*base)
            .group_by(SalesStock.product_id)
            .subquery()
        )
        available = case((Product.material_id.isnot(None), by_item.c.qty), else_=by_product.c.qty)
        rows = (
            db.query(
                Product.id, Product.item_code, Product.name, Product.description, Product.category_id,
                Product.items_brand_id, Product.unit_of_measure, Product.selling_price, Product.active,
                available.label("available_quantity"),
            )
            .outerjoin(by_item, by_item.c.key == Product.material_id)
            .outerjoin(by_product, by_product.c.key == Product.id)
            .filter(Product.active == True, available > 0)  # noqa: E712
            .order_by(Product.name)
            .all()
        )
        return [
            {
                "id": r.id,
                "product_code": r.item_code,
                "product_name": r.name,
                "description": r.description,
                "category_id": r.category_id,
                "brand_id": r.items_brand_id,
                "unit_of_measure": r.unit_of_measure,
                "selling_price": float(r.selling_price) if r.selling_price is not None else None,
                "status": r.active,
                "available_quantity": r.available_quantity,
            }
            for r in rows
        ]

    def validate_product_availability(self, db: Session, product_id: int, requested_quantity: int, branch_code: Optional[str] = None, source_quote_id: Optional[int] = None):
        """
        Validate if a product is available in sales stock with sufficient quantity.
        
        Args:
            db: Database session
            product_id: ID of the product to check
            requested_quantity: Quantity requested for the invoice
            
        Raises:
            HTTPException: If product is not available or insufficient quantity
        """
        # Count available stock of this product's item (or of the product when it has none)
        stock_key = stock_key_filter(db, product_id)
        available_count = db.query(func.coalesce(func.sum(SalesStock.quantity), 0)).filter(
            stock_key,
            SalesStock.status == StockStatus.AVAILABLE,
            SalesStock.is_active == True,
            *([SalesStock.branch_code == branch_code] if branch_code else []),
        ).scalar() or 0
        if source_quote_id:
            # units procured for (reserved to) the order's source quotation are consumed first by create_invoice
            from app.modules.sales.quotation_models import SalesQuoteItem
            available_count += db.query(func.coalesce(func.sum(SalesStock.quantity), 0)).join(
                SalesQuoteItem, SalesStock.reserved_for_quote_item_id == SalesQuoteItem.id
            ).filter(
                SalesQuoteItem.quote_id == source_quote_id,
                stock_key,
                SalesStock.status == StockStatus.RESERVED,
                SalesStock.is_active == True,
            ).scalar() or 0
        
        if available_count == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Product ID {product_id} is not available in sales stock"
            )
        
        if available_count < requested_quantity:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Insufficient stock for product ID {product_id}. Requested: {requested_quantity}, Available: {available_count}"
            )
    
    @staticmethod
    def _forfeit_voucher_remainder(db: Session, voucher, redeemed: Decimal, invoice_no: str, user_id: int) -> None:
        """Post the forfeited remainder of a one-time-use voucher (Dr 2510 / Cr other income)."""
        forfeited = (Decimal(str(voucher.balance or 0)) - Decimal(str(redeemed))).quantize(Decimal("0.01"))
        if forfeited <= 0:
            return
        try:
            from app.modules.sales.accounting_integration import SalesAccountingIntegration
            SalesAccountingIntegration(db).post_gift_voucher_forfeit_to_gl(voucher, forfeited, invoice_no, user_id)
        except Exception as e:  # never block the sale; the failure is also recorded by the GL service
            logger.error(f"Voucher forfeit GL posting failed for {voucher.barcode_no}: {e}")

    @staticmethod
    def _is_superuser(db: Session, user_id: int) -> bool:
        from app.auth.models import User as _User
        u = db.query(_User).filter(_User.id == user_id).first()
        return bool(u and getattr(u, 'is_superuser', False))

    def create_invoice(self, db: Session, invoice_data: schemas.InvoiceCreate, user_id: int):
        # ── Validate branch is active ──
        from app.common.branch_validation import validate_branch_is_active
        validate_branch_is_active(db, invoice_data.branch_code)

        # ── Validate customer is active ──
        from app.modules.customers.models import Customer
        customer = db.query(Customer).filter(Customer.id == invoice_data.customer_id).first()
        if not customer:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Customer with id {invoice_data.customer_id} not found"
            )
        if not customer.active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Customer '{customer.customer_name}' is inactive. Please reactivate the customer before creating an invoice."
            )

        # ── Validate customer agent is active (if provided) ──
        customer_agent_id = getattr(invoice_data, 'customer_agent_id', None)
        if customer_agent_id:
            agent = db.query(Customer).filter(Customer.id == customer_agent_id).first()
            if agent and not agent.active:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Customer agent '{agent.customer_name}' is inactive. Please reactivate the agent before creating an invoice."
                )

        # ── Validate all products are active ──
        from app.modules.products.models import Product
        product_ids = [item_data.product_id for item_data in invoice_data.items]
        inactive_products = db.query(Product).filter(
            Product.id.in_(product_ids), Product.active == False
        ).all()
        if inactive_products:
            product = inactive_products[0]
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Product '{product.name}' (ID: {product.id}) is inactive. Please reactivate the product before adding it to an invoice."
            )

        # ── Validate coupon is still active (if provided) ──
        coupon_id = getattr(invoice_data, 'cupon_id', None)
        if coupon_id:
            from app.modules.customers.models import CustomerCuponCodes
            coupon = db.query(CustomerCuponCodes).filter(CustomerCuponCodes.id == coupon_id).first()
            if coupon and not coupon.active:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="The coupon is no longer active. Please remove it and try again."
                )

        # ── CRITICAL: Lock and validate all barcodes are still available ──
        # This must happen BEFORE any invoice/item creation to prevent two concurrent
        # requests from selling the same physical stock item across two browser tabs.
        # Using SELECT ... FOR UPDATE serialises concurrent transactions at DB level.
        barcodes_in_order = [
            item.barcode for item in invoice_data.items if getattr(item, 'barcode', None)
        ]
        if barcodes_in_order:
            # Detect duplicate barcodes within the same order
            seen_barcodes: set = set()
            for bc in barcodes_in_order:
                if bc in seen_barcodes:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Barcode '{bc}' appears more than once in this order."
                    )
                seen_barcodes.add(bc)

            # Lock all stock rows for this order in a single query to avoid deadlocks
            locked_items = (
                db.query(SalesStock)
                .filter(
                    SalesStock.barcode.in_(barcodes_in_order),
                    SalesStock.status == StockStatus.AVAILABLE,
                    SalesStock.branch_code == invoice_data.branch_code,
                )
                .with_for_update()
                .all()
            )
            locked_barcodes = {item.barcode for item in locked_items}
            unavailable = [bc for bc in barcodes_in_order if bc not in locked_barcodes]
            if unavailable:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"The following item(s) are no longer available in stock and "
                        f"may have been sold in another transaction: "
                        f"{', '.join(unavailable)}. Please remove them and try again."
                    ),
                )

        # Calculate subtotal and gross_total from items (after item-level discounts)
        subtotal = Decimal("0")
        gross_total = Decimal("0")
        is_tax_invoice = getattr(invoice_data, 'is_tax_invoice', False)
        tax_rate = Decimal(str(getattr(invoice_data, 'tax_rate', 0) or 0))
        for item in invoice_data.items:
            # M1: the subtotal is the sum of the rounded printed line totals (the document foots)
            item_gross, _item_disc, item_net = line_amounts(item.quantity, item.selling_price, getattr(item, 'discount_percent', 0) or 0)
            gross_total += item_gross
            subtotal += item_net
        _assert_order_value(subtotal)  # M2/M7: before any stock is touched
        
        # Get discount parameters for combined validation
        # Flow: Normalize → Item Discount → Coupon → Invoice Discount → Tax
        coupon_amount = Decimal(str(getattr(invoice_data, 'cupon_amount', 0) or 0))
        discount_percent = Decimal(str(getattr(invoice_data, 'discount_percent', 0) or 0))
        discount_amount_input = Decimal(str(getattr(invoice_data, 'discount_amount', 0) or 0))
        
        # For inclusive pricing, normalize subtotal to net
        net_subtotal = subtotal / (Decimal('1') + tax_rate / Decimal('100')) if is_tax_invoice and tax_rate > 0 else subtotal
        
        # ── Server-side coupon validation — never trust the client-sent amount ──
        coupon_id_input = getattr(invoice_data, 'cupon_id', None)
        if coupon_amount > 0 and not coupon_id_input:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A coupon discount was sent without a coupon. Please re-apply the coupon.",
            )
        if coupon_id_input and coupon_amount > 0:
            from app.modules.customers.models import CustomerCuponCodes
            from app.modules.customers.service import coupon_service
            from app.modules.customers import schemas as customer_schemas

            coupon_row = db.query(CustomerCuponCodes).filter(
                CustomerCuponCodes.id == coupon_id_input
            ).first()
            if not coupon_row:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Coupon not found",
                )
            coupon_validation = coupon_service.validate_coupon(
                db,
                customer_schemas.CouponValidationRequest(
                    coupon_code=coupon_row.cupon_code,
                    customer_id=invoice_data.customer_id,
                    invoice_subtotal=net_subtotal,
                    line_items=[
                        customer_schemas.LineItemForCoupon(
                            product_id=i.product_id,
                            quantity=i.quantity,
                            selling_price=Decimal(str(i.selling_price)),
                        )
                        for i in invoice_data.items
                    ],
                ),
            )
            if not coupon_validation.valid:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Coupon cannot be applied: {coupon_validation.message}",
                )
            max_coupon_discount = Decimal(str(coupon_validation.calculated_discount or 0))
            if coupon_amount > max_coupon_discount + Decimal("0.01"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Coupon discount (Rs. {coupon_amount:,.2f}) exceeds the allowed "
                        f"discount for this coupon (Rs. {max_coupon_discount:,.2f})"
                    ),
                )
        
        # Calculate coupon discount percentage (applied first on net subtotal)
        coupon_discount_percent = (coupon_amount / net_subtotal * 100) if net_subtotal > 0 else Decimal("0")
        # Calculate amount after coupon for invoice discount percentage
        after_coupon = net_subtotal - coupon_amount
        # Calculate invoice discount percentage (applied after coupon)
        invoice_discount_percent = Decimal("0")
        if discount_percent > 0:
            invoice_discount_percent = discount_percent
        elif discount_amount_input > 0 and after_coupon > 0:
            invoice_discount_percent = (discount_amount_input / after_coupon * 100)
        
        # Validate all products are available in sales stock before creating invoice
        from app.modules.products.repository import minimum_price_repository
        for item_data in invoice_data.items:
            self.validate_product_availability(db, item_data.product_id, item_data.quantity, invoice_data.branch_code, getattr(invoice_data, 'source_quote_id', None))

            # Server-authoritative minimum price. NEVER trust the client-supplied
            # item_data.minimum_selling_price — look the floor up from the
            # MinimumPrice table so a tampered payload (e.g. min=0) cannot sell
            # below the configured floor. No configured floor => no lower bound.
            _min_row = minimum_price_repository.get_current_for_product(db, item_data.product_id)
            min_price = Decimal(str(_min_row.minimum_price)) if _min_row else Decimal("0")
            # Reflect the true floor on the item so downstream storage/display
            # records the authoritative value rather than the client's.
            item_data.minimum_selling_price = float(min_price)

            # Validate selling price is not below minimum price
            if Decimal(str(item_data.selling_price)) < min_price:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Selling price ({item_data.selling_price}) cannot be less than minimum price ({min_price}) for product ID {item_data.product_id}"
                )

            # Validate effective price after ALL discounts (item + coupon + invoice) is not below minimum price
            item_discount_percent = Decimal(str(getattr(item_data, 'discount_percent', 0) or 0))
            
            # Step 1: Apply item discount
            price_after_item_discount = Decimal(str(item_data.selling_price)) * (Decimal('1') - item_discount_percent / Decimal('100'))
            
            # For inclusive, normalize to net
            if is_tax_invoice and tax_rate > 0:
                price_after_item_discount = price_after_item_discount / (Decimal('1') + tax_rate / Decimal('100'))
            
            # Step 2: Apply coupon discount (proportionally)
            price_after_coupon = price_after_item_discount * (Decimal('1') - coupon_discount_percent / Decimal('100'))
            
            # Step 3: Apply invoice discount (proportionally)
            effective_price = price_after_coupon * (Decimal('1') - invoice_discount_percent / Decimal('100'))
            
            if effective_price < min_price:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Effective price after all discounts ({float(effective_price):.2f}) cannot be less than minimum price ({min_price}) for product ID {item_data.product_id}"
                )
        
        # Extract payment details before creating invoice dict
        cheque_number = getattr(invoice_data, 'cheque_number', None)
        cheque_bank = getattr(invoice_data, 'cheque_bank', None)
        cheque_date_str = getattr(invoice_data, 'cheque_date', None)
        card_ref_number = getattr(invoice_data, 'card_ref_number', None)
        card_holder_name = getattr(invoice_data, 'card_holder_name', None)
        bank_transfer_ref = getattr(invoice_data, 'bank_transfer_ref', None)
        bank_name = getattr(invoice_data, 'bank_name', None)
        
        # Get payment method
        payment_method = invoice_data.payment_method.lower() if invoice_data.payment_method else ""
        is_credit_payment = payment_method == "credit" or (getattr(invoice_data, 'credit_amount', 0) or 0) > 0
        credit_validation = None

        # A bank transfer needs the bank and the reference to be verified against; a cheque needs its number and bank.
        if (invoice_data.bank_transfer_amount or 0) > 0 and not (bank_name and bank_transfer_ref):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A bank transfer needs the bank name and the reference number.",
            )
        if (invoice_data.cheque_amount or 0) > 0 and not (cheque_number and cheque_bank):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A cheque payment needs the cheque number and the bank.",
            )
        
        # Calculate tax rate (discount values already calculated above)
        tax_rate = Decimal(str(getattr(invoice_data, 'tax_rate', 0) or 0))
        
        # Get coupon ID for storage
        coupon_id = getattr(invoice_data, 'cupon_id', None)
        
        # Calculation Order:
        # 1. Subtotal (after item discounts)
        # 2. Normalize (convert to net for inclusive)
        # 3. Coupon Discount (-)
        # 4. Invoice Discount (-)
        # 5. Tax (recalculate on final net)
        # 6. Grand Total = Net + Tax
        # 7. Voucher / Credit Note / Service Charge
        
        # Step 2: Normalize to net for inclusive
        if is_tax_invoice and tax_rate > 0:
            net_subtotal_calc = money(subtotal / (Decimal('1') + tax_rate / Decimal('100')))
        else:
            net_subtotal_calc = money(subtotal)
        
        # Step 3: Coupon (on net subtotal)
        after_coupon_calc = money(net_subtotal_calc - coupon_amount)
        
        # Step 4: Invoice discount (after coupon)
        calculated_discount = Decimal("0")
        if discount_percent > 0:
            calculated_discount = money(after_coupon_calc * (discount_percent / Decimal('100')))
        elif discount_amount_input > 0:
            calculated_discount = money(discount_amount_input)
        final_net = money(after_coupon_calc - calculated_discount)
        
        # Step 5: Tax - recalculate on final net (same formula for both inclusive & exclusive)
        tax_amount = money(final_net * (tax_rate / Decimal('100'))) if tax_rate > 0 else Decimal("0.00")
        
        # Step 6: Grand total = Net + Tax
        subtotal_final = final_net
        grand_total = money(final_net + tax_amount)
        after_tax = grand_total
        _assert_order_value(after_tax)
        
        # Get voucher payment amount
        gift_voucher_id = getattr(invoice_data, 'gift_voucher_id', None)
        gift_voucher_amount = Decimal(str(getattr(invoice_data, 'gift_voucher_amount', 0) or 0))
        
        # Check for multiple voucher redemptions
        voucher_redemptions = getattr(invoice_data, 'voucher_redemptions', []) or []
        total_voucher_amount = Decimal("0")
        if voucher_redemptions:
            # Use total from multiple vouchers
            total_voucher_amount = sum(Decimal(str(r.amount_to_redeem)) for r in voucher_redemptions)
        elif gift_voucher_amount > 0:
            # Use legacy single voucher. A voucher amount is a payment tender:
            # it is only valid when backed by the voucher it redeems, otherwise
            # a client could discount any order for free.
            if not gift_voucher_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="A gift voucher amount was sent without a gift voucher. Please select the voucher to redeem.",
                )
            total_voucher_amount = gift_voucher_amount
        
        # Step 5: After voucher
        after_voucher = after_tax - total_voucher_amount
        
        # Step 6: Credit note redemption
        credit_note_amount = Decimal(str(getattr(invoice_data, 'credit_note_amount', 0) or 0))
        if credit_note_amount > 0:
            # Validate customer has sufficient credit balance
            from app.modules.finance.service import CustomerCreditNoteService
            credit_service = CustomerCreditNoteService(db)
            # C2: lock the customer's credit note rows and re-read the balance under the lock, so parallel
            # redemptions serialise (the lock is held until this order's transaction commits)
            available_balance = Decimal(str(credit_service.get_customer_credit_balance(invoice_data.customer_id, lock=True)))
            
            if credit_note_amount > available_balance:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Insufficient credit balance. Available: Rs. {available_balance:.2f}, Requested: Rs. {credit_note_amount:.2f}"
                )
            
            # Credit note cannot exceed amount due
            if credit_note_amount > after_voucher:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Credit note amount (Rs. {credit_note_amount:.2f}) cannot exceed invoice amount (Rs. {after_voucher:.2f})"
                )
        
        after_credit_note = after_voucher - credit_note_amount

        # Step 6b (H8): customer advance. Validate and size it here (row locked) so the payable, the service
        # charge and the credit-limit check all see the order net of the advance; it is consumed further down.
        advance_payment_id = getattr(invoice_data, 'customer_advance_payments_id', None)
        advance_deducted = Decimal("0")
        advance_row = None
        if advance_payment_id:
            from app.modules.customers.models import CustomerAdvancePayments
            advance_row = db.query(CustomerAdvancePayments).filter(
                CustomerAdvancePayments.id == advance_payment_id
            ).with_for_update().first()
            if advance_row is None or not advance_row.active:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The customer advance payment was not found or is not active.")
            if advance_row.customer_id != invoice_data.customer_id:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The customer advance payment belongs to a different customer.")
            advance_remaining = (
                Decimal(str(advance_row.payment_amount)) - Decimal(str(advance_row.applied_amount or 0))
            ).quantize(Decimal("0.01"))
            if advance_row.is_fully_applied or advance_remaining <= 0:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The customer advance payment has no balance left.")
            requested_advance = getattr(invoice_data, 'customer_advance_amount', None)
            if requested_advance is not None:
                requested_advance = Decimal(str(requested_advance)).quantize(Decimal("0.01"))
                if requested_advance <= 0:
                    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The advance amount to apply must be greater than zero.")
                if requested_advance > advance_remaining:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Advance amount (Rs. {requested_advance:.2f}) exceeds the advance balance (Rs. {advance_remaining:.2f}).",
                    )
                if requested_advance > after_credit_note:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Advance amount (Rs. {requested_advance:.2f}) exceeds the amount due on the order (Rs. {after_credit_note:.2f}).",
                    )
                advance_deducted = requested_advance
            else:
                advance_deducted = min(advance_remaining, max(after_credit_note, Decimal("0")))
            if advance_deducted <= 0:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="There is nothing on this order for the advance to be applied to.")
            after_credit_note = after_credit_note - advance_deducted
        
        # Step 7: Calculate service charges for card payments (on remaining amount after credit note)
        # Use the service charge from payment_adjustments (sent by frontend from PaymentCard table)
        service_charge_rate = Decimal("0")
        service_charge_amount = Decimal("0")
        payment_adjustments = Decimal(str(getattr(invoice_data, 'payment_adjustments', 0) or 0))
        if payment_method == "card" and payment_adjustments > 0:
            # Frontend calculated service charge from PaymentCard.service_charge_percent
            service_charge_amount = payment_adjustments
            if after_credit_note > 0:
                service_charge_rate = service_charge_amount / after_credit_note
        elif payment_method == "card_amex":
            service_charge_rate = Decimal("0.03")  # 3% for Amex (legacy fallback)
            service_charge_amount = money(after_credit_note * service_charge_rate)
        elif payment_method in ["card_visa", "card_mastercard"]:
            service_charge_rate = Decimal("0.027")  # 2.7% for Visa/Mastercard (legacy fallback)
            service_charge_amount = money(after_credit_note * service_charge_rate)
        
        # Step 8: Calculate grand total (remaining amount to pay)
        grand_total = money(after_credit_note + service_charge_amount)

        # Define immediate_payment and total_prepaid
        immediate_payment = (
            Decimal(str(invoice_data.cash_amount or 0)) +
            Decimal(str(invoice_data.card_visa_amount or 0)) +
            Decimal(str(invoice_data.card_mastercard_amount or 0)) +
            Decimal(str(invoice_data.card_amex_amount or 0)) +
            Decimal(str(invoice_data.cheque_amount or 0))
        )
        total_prepaid = total_voucher_amount + credit_note_amount

        # Comprehensive credit sale validation (BLOCKING validations)
        # #8: override_credit_validation is honoured only for superusers.
        if getattr(invoice_data, 'override_credit_validation', False) and not self._is_superuser(db, user_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="override_credit_validation can only be used by a superuser.",
            )
        # #9: credit_amount is never client-controlled: order total minus other payments.
        credit_from_payments = max(
            grand_total - immediate_payment - Decimal(str(invoice_data.bank_transfer_amount or 0)),
            Decimal("0"),
        )
        credit_override_note = None
        if is_credit_payment and getattr(invoice_data, 'override_credit_validation', False):
            # Superuser override: skips the time window and the blocking checks, but the
            # customer row lock and the limit bookkeeping still run, so parallel
            # overrides serialise and an over-limit order is flagged for the approver.
            _ov_customer = db.query(Customer).filter(
                Customer.id == invoice_data.customer_id
            ).with_for_update().first()
            if _ov_customer is not None:
                _ov_outstanding = customer_credit_service._calculate_outstanding_credit(db, invoice_data.customer_id)
                _ov_limit = Decimal(str(_ov_customer.max_credit_limit or 0))
                _ov_new_total = _ov_outstanding + credit_from_payments
                if _ov_new_total > _ov_limit:
                    credit_override_note = (
                        f"CREDIT LIMIT OVERRIDDEN by superuser: limit Rs. {_ov_limit:,.2f}, "
                        f"outstanding before Rs. {_ov_outstanding:,.2f}, new total Rs. {_ov_new_total:,.2f}, "
                        f"exceeds limit by Rs. {(_ov_new_total - _ov_limit):,.2f}"
                    )
                else:
                    credit_override_note = "Credit validation overridden by superuser (within limit)"
        if is_credit_payment and not getattr(invoice_data, 'override_credit_validation', False):
            # Lock the customer row to serialise concurrent credit-sale requests
            # for the same customer — prevents two requests from both reading the
            # same available-credit and exceeding the limit.
            db.query(Customer).filter(
                Customer.id == invoice_data.customer_id
            ).with_for_update().first()

            # Calculate credit amount portion for validation
            calculated_credit = credit_from_payments
                
            # Use comprehensive validation - blocking by default
            credit_validation = customer_credit_service.validate_credit_sale_comprehensive(
                db,
                invoice_data.customer_id,
                Decimal(str(calculated_credit)),
                skip_time_check=False,  # Enforce time restriction
                allow_over_limit=False  # Block if credit limit exceeded
            )
            
            # BLOCK if validation fails
            if not credit_validation.get("allowed", True):
                errors = credit_validation.get("errors", [])
                error_message = "; ".join(errors) if errors else "Credit sale validation failed"
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=error_message
                )
        
        # Create invoice dict
        invoice_dict = invoice_data.model_dump(exclude={
            'items', 'cheque_number', 'cheque_bank', 'cheque_date', 
            'card_ref_number', 'card_holder_name', 'bank_transfer_ref', 
            'bank_name', 'tax_rate', 'discount_percent', 'discount_amount',
            'cupon_id', 'cupon_amount',  # We'll set these explicitly below
            'gift_voucher_id', 'gift_voucher_amount',  # We'll handle voucher separately
            'voucher_redemptions',  # Array field - not stored in Invoice table
            'agent_commission_rate', 'agent_commission_amount',  # Drive the commission entry, not Invoice columns
            'credit_terms', 'override_credit_validation', 'customer_advance_amount'
        })
        
        # Override sale_rep_id with the logged-in user
        invoice_dict['sale_rep_id'] = user_id
        invoice_dict['created_by'] = user_id
        
        # Server-side sequential invoice number generation
        invoice_dict['invoice_no'] = self._get_next_invoice_number(db, invoice_data.branch_code)
        # Back-fill the request object so downstream payment/voucher records
        # (built from invoice_data.invoice_no) reference the real number instead
        # of the None the client sent.
        invoice_data.invoice_no = invoice_dict['invoice_no']
        
        invoice_dict['created_date'] = tz.today()
        invoice_dict['created_date_time'] = tz.now()
        invoice_dict['status'] = True
        
        # Set calculated totals
        invoice_dict['is_tax_invoice'] = bool(is_tax_invoice)
        invoice_dict['subtotal'] = float(subtotal_final)
        invoice_dict['tax_rate'] = float(tax_rate)
        invoice_dict['tax_amount'] = float(tax_amount)
        invoice_dict['discount_percent'] = float(discount_percent)
        invoice_dict['discount_amount'] = float(calculated_discount)
        invoice_dict['service_charge_rate'] = float(service_charge_rate)
        invoice_dict['service_charge_amount'] = float(service_charge_amount)
        invoice_dict['grand_total'] = float(grand_total)
        
        # Calculate final credit amount for the DB field
        if is_credit_payment:
            calculated_credit = credit_from_payments
            invoice_dict['credit_amount'] = float(calculated_credit)
        else:
            invoice_dict['credit_amount'] = 0
        
        # Set voucher fields (already calculated above)
        invoice_dict['gift_voucher_id'] = gift_voucher_id
        invoice_dict['gift_voucher_amount'] = float(total_voucher_amount)
        
        # Set credit note amount
        invoice_dict['credit_note_amount'] = float(credit_note_amount)
        
        # Amount after voucher and credit note is in grand_total
        amount_after_voucher = grand_total

        if amount_after_voucher < 0:
            amount_after_voucher = Decimal("0")
        
        # Total amount prepaid (voucher + credit note)
        total_prepaid = total_voucher_amount + credit_note_amount
        
        # ═══════════════════════════════════════════════════════════════
        # Gap 4: Auto-deduct customer advance payment balance
        # If invoice has a customer_advance_payments_id, deduct from
        # the advance remaining_amount and track as prepaid
        # ═══════════════════════════════════════════════════════════════
        # (validated + sized + locked in step 6b above; grand_total / amount_after_voucher are already net of
        # the advance, exactly like a voucher or credit note, so only the advance row is consumed here)
        advance_for_gl = None  # Store for GL posting later
        if advance_row is not None and advance_deducted > 0:
            advance = advance_row
            advance.applied_amount = Decimal(str(advance.applied_amount or 0)) + advance_deducted
            advance.remaining_amount = Decimal(str(advance.payment_amount)) - Decimal(str(advance.applied_amount))
            if advance.remaining_amount <= 0:
                advance.remaining_amount = Decimal("0")
                advance.is_fully_applied = True
            total_prepaid += advance_deducted
            advance_for_gl = advance  # Save for GL posting
        
        # Set payment tracking fields
        immediate_payment = (
            Decimal(str(invoice_data.cash_amount or 0)) +
            Decimal(str(invoice_data.card_visa_amount or 0)) +
            Decimal(str(invoice_data.card_mastercard_amount or 0)) +
            Decimal(str(invoice_data.card_amex_amount or 0)) +
            Decimal(str(invoice_data.cheque_amount or 0))
        )
        # L1: tenders must equal the payable. Half the smallest currency unit is the only slack (float noise);
        # a customer short by 0.04 is NOT written off, and cash handed over in excess is returned as change.
        overpaid = immediate_payment - grand_total
        change_due = Decimal("0")
        if overpaid > PAYMENT_EPSILON:
            overpaid = overpaid.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            cash_in = Decimal(str(invoice_data.cash_amount or 0))
            if is_credit_payment or payment_method == "bank_transfer" or overpaid > cash_in:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"The payments entered ({float(immediate_payment):.2f}) are more than the amount due "
                        f"({float(grand_total):.2f}). Only cash can be over-tendered."
                    ),
                )
            # the difference is change handed back: record what was kept
            invoice_data.cash_amount = float(cash_in - overpaid)
            invoice_dict['cash_amount'] = invoice_data.cash_amount
            immediate_payment -= overpaid
            change_due = overpaid

        if is_credit_payment:
            # Credit payment - needs approval, unpaid until settled
            invoice_dict['approval'] = False
            invoice_dict['approval_status'] = "pending_approval"
            # Convention (same as cash orders): grand_total is already NET of
            # voucher / credit note / advance, so paid_amount counts only the
            # tenders received against it => paid + balance_due == grand_total.
            invoice_dict['paid_amount'] = float(immediate_payment)
            invoice_dict['balance_due'] = float(amount_after_voucher - immediate_payment)
            # M3: nothing tendered -> unpaid, something tendered but a balance remains -> partial, no balance -> paid
            _credit_balance = amount_after_voucher - immediate_payment
            if _credit_balance <= 0:
                invoice_dict['payment_status'] = PaymentStatus.PAID
            elif immediate_payment > 0:
                invoice_dict['payment_status'] = PaymentStatus.PARTIAL
            else:
                invoice_dict['payment_status'] = PaymentStatus.UNPAID
        elif payment_method == "bank_transfer":
            # SAL-03: the transfer (plus any other tender) must cover the order exactly - verification later books
            # the whole order as paid, so a short transfer would leave revenue unposted and the shortfall uncollected.
            _bt_total = immediate_payment + Decimal(str(invoice_data.bank_transfer_amount or 0))
            if abs(_bt_total - grand_total) > PAYMENT_EPSILON:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"The bank transfer and other payments ({float(_bt_total):.2f}) must equal the amount due "
                        f"({float(grand_total):.2f})."
                    ),
                )
            # Bank transfer - needs verification by finance manager
            invoice_dict['approval'] = False
            invoice_dict['approval_status'] = "pending_bank_verification"
            invoice_dict['bank_transfer_status'] = "pending_verification"
            # grand_total is already net of voucher / credit note: nothing has
            # been tendered against it until the transfer is verified.
            invoice_dict['paid_amount'] = 0
            invoice_dict['balance_due'] = float(amount_after_voucher)
            invoice_dict['payment_status'] = PaymentStatus.UNPAID
        else:
            # Cash/Card/Cheque - auto-approved and fully paid.
            # Reconcile the tendered amount against the net grand total before
            # marking PAID. `grand_total` here is already net of voucher/credit
            # note/advance, so cash+card+cheque tendered must cover it (cash may
            # exceed it → change). Without this a client could post e.g.
            # cash_amount=10 on a 1000 invoice and have it recorded fully paid.
            if immediate_payment + PAYMENT_EPSILON < grand_total:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Insufficient payment: tendered amount "
                        f"({float(immediate_payment):.2f}) does not cover the invoice "
                        f"total ({float(grand_total):.2f}); short by {float(grand_total - immediate_payment):.2f}."
                    ),
                )
            invoice_dict['approval'] = True
            invoice_dict['approval_status'] = DocumentStatus.COMPLETED
            invoice_dict['paid_amount'] = float(grand_total)  # Full grand total is paid (voucher + payment method)
            invoice_dict['balance_due'] = 0
            invoice_dict['payment_status'] = PaymentStatus.PAID
        
        # Handle coupon/discount code
        coupon_id = getattr(invoice_data, 'cupon_id', None)
        coupon_amount = getattr(invoice_data, 'cupon_amount', 0) or 0
        invoice_dict['cupon_id'] = coupon_id
        invoice_dict['cupon_amount'] = float(coupon_amount)
        
        # Handle cheque date
        if cheque_date_str:
            try:
                invoice_dict['cheque_date'] = cheque_date_str if isinstance(cheque_date_str, date) else datetime.strptime(str(cheque_date_str), '%Y-%m-%d').date()
            except (ValueError, TypeError):
                logger.warning("Invalid cheque_date %r, defaulting to today", cheque_date_str)
                invoice_dict['cheque_date'] = tz.today()
        else:
            invoice_dict['cheque_date'] = tz.today()
        
        # Create payment records based on payment method
        cheque_payment_id = None
        card_payment_id = None
        bank_transfer_id = None
        
        # Handle cheque payment
        if payment_method == "cheque" and cheque_number:
            from app.modules.customers.models import Customer as _Customer
            _cheque_customer = db.query(_Customer).filter(
                _Customer.id == invoice_data.customer_id
            ).first()
            cheque_payment = ChequePayments(
                cheque_number=str(cheque_number).strip(),
                branch_code=invoice_data.branch_code,
                from_party=((_cheque_customer.customer_name if _cheque_customer else None)
                            or card_holder_name or "Customer")[:50],
                bank=cheque_bank or "",
                amount=invoice_data.cheque_amount or 0,
                cheque_date=invoice_dict['cheque_date'],
                deposit_date=tz.today(),
                remark=invoice_data.remarks or "",
                payment_for="Sales Invoice",
                invoice_no=invoice_dict['invoice_no']
            )
            db.add(cheque_payment)
            db.flush()
            cheque_payment_id = cheque_payment.id
            
            # Gap 5: Auto-create bank deposit record for cheque payment
            # Cheque needs to be deposited to bank; create a pending bank deposit record
            cheque_bank_deposit = BankDeposits(
                deposits_amount=invoice_data.cheque_amount or 0,
                remarks=f"Cheque deposit - Cheque No: {cheque_number}, Bank: {cheque_bank or 'N/A'}",
                created_date=tz.now(),
                branch_code=invoice_data.branch_code,
                bank_name=cheque_bank or "",
                user_id=user_id,
                payment_for="Cheque Deposit - Sales Invoice",
                invoice_no=invoice_data.invoice_no,
                verified=False,
                returned=False,
                status=DocumentStatus.PENDING
            )
            db.add(cheque_bank_deposit)
            db.flush()
            cheque_payment.bank_deposit_id = cheque_bank_deposit.id
        
        # Handle card payment
        if payment_method in ["card_visa", "card_mastercard", "card_amex"] or payment_method == "card":
            card_type_map = {
                "card_visa": "VISA",
                "card_mastercard": "MASTER",
                "card_amex": "AMEX"
            }
            card_amount = (
                invoice_data.card_visa_amount or 
                invoice_data.card_mastercard_amount or 
                invoice_data.card_amex_amount or 0
            )
            card_payment = CardPayments(
                card_type=card_type_map.get(payment_method, "VISA"),
                amount=card_amount,
                date_time=tz.now(),
                remark=card_holder_name or "",
                ref_number=card_ref_number or "",
                invoice_no=invoice_data.invoice_no,
                deposited=False  # Starts as not deposited; confirmed when batch-deposited to bank
            )
            db.add(card_payment)
            db.flush()
            card_payment_id = card_payment.id
        
        # Handle bank transfer
        if payment_method == "bank_transfer":
            bank_deposit = BankDeposits(
                deposits_amount=invoice_data.bank_transfer_amount or 0,
                remarks=f"Ref: {bank_transfer_ref}" if bank_transfer_ref else "",
                created_date=tz.now(),
                branch_code=invoice_data.branch_code,
                bank_name=bank_name or "",
                user_id=user_id,
                payment_for="Sales Invoice",
                invoice_no=invoice_data.invoice_no,
                verified=False,
                returned=False
            )
            db.add(bank_deposit)
            db.flush()
            bank_transfer_id = bank_deposit.id
        
        # Handle credit payment - create CreditPayments record
        credit_payment_id = None
        if is_credit_payment:
            from app.modules.finance.models import CreditPayments
            from app.modules.customers.models import Customer
            
            # Get customer for credit terms
            customer = db.query(Customer).filter(Customer.id == invoice_data.customer_id).first()
            credit_days = customer.credit_days if customer else 30
            from app.modules.finance.payment_terms import party_due_date
            due_date = party_due_date(db, customer, tz.today())
            invoice_dict['due_date'] = due_date
            
            credit_payment = CreditPayments(
                customer_id=invoice_data.customer_id,
                amount=invoice_dict['credit_amount'],
                credit_terms=getattr(invoice_data, 'credit_terms', None) or f"{credit_days} days",
                due_date=due_date,
                status=DocumentStatus.PENDING,  # Will be updated when approved
                created_date=tz.now()
            )
            db.add(credit_payment)
            db.flush()
            credit_payment_id = credit_payment.id
            log_audit(
                db, user_id=user_id or 0, action="create",
                entity_type="credit_payment", entity_id=credit_payment.id,
                changes={"amount": str(credit_payment.amount), "customer_id": credit_payment.customer_id},
            )
        
        # Set payment record IDs
        invoice_dict['cheque_payment_id'] = cheque_payment_id
        invoice_dict['card_payment_id'] = card_payment_id
        invoice_dict['bank_transfer_id'] = bank_transfer_id
        invoice_dict['credit_payment_id'] = credit_payment_id
        
        invoice = Invoice(**invoice_dict)
        db.add(invoice)
        db.flush()
        set_stock_reference(db, "sales_order", invoice.id, invoice.invoice_no)
        
        # Create invoice items and handle sales stock
        for item_data in invoice_data.items:
            item_dict = item_data.model_dump()
            item_dict['invoice_id'] = invoice.id
            item_dict['created_date'] = tz.now()
            
            # Get barcode from item_dict (keep it for reference)
            barcode = item_dict.get('barcode', None)
            quantity_req = int(item_dict.get('quantity') or 1)
            
            # Resolve the physical stock units this line consumes.
            allocated_units: list = []
            # Stock of the product's item (any product linked to it), else the product's own.
            stock_key = stock_key_filter(db, item_dict['product_id'])
            if barcode:
                # Lock the stock row to prevent two invoices reserving the same item.
                # A scanned unit fits the line when it is stock of the line product's item.
                stock_item = db.query(SalesStock).filter(
                    SalesStock.barcode == barcode,
                    SalesStock.status == StockStatus.AVAILABLE,
                    SalesStock.branch_code == invoice_dict['branch_code'],
                    stock_key,
                ).with_for_update().first()
                if stock_item:
                    allocated_units = [stock_item]
            else:
                # No barcode scanned: auto-allocate real units. Without this,
                # nothing ever marked stock sold for barcode-less lines, so the
                # same unit could be sold forever (sequentially AND in races).
                # SKIP LOCKED makes two concurrent sales of the last unit
                # serialise: the loser sees fewer rows and gets a clean 409.
                #
                # Stock committed to this line's source quotation (received
                # via a PO raised specifically for it) is consumed first —
                # it must not be taken by another customer's sale before this
                # one, even though it's technically "reserved" not "available".
                reserved_units: list = []
                source_quote_id = invoice_dict.get('source_quote_id')
                if source_quote_id:
                    from app.modules.sales.quotation_models import SalesQuoteItem
                    quote_item = db.query(SalesQuoteItem).filter(
                        SalesQuoteItem.quote_id == source_quote_id,
                        SalesQuoteItem.product_id == item_dict['product_id'],
                    ).first()
                    if quote_item:
                        reserved_rows = (
                            db.query(SalesStock)
                            .filter(
                                SalesStock.reserved_for_quote_item_id == quote_item.id,
                                SalesStock.status == StockStatus.RESERVED,
                                SalesStock.is_active == True,
                            )
                            .order_by(*FEFO_ORDER)
                            .with_for_update(skip_locked=True)
                            .limit(quantity_req)
                            .all()
                        )
                        # A batch/none lot is split so only the units this line
                        # needs are consumed (serial rows are always whole).
                        reserved_units = take_units(db, reserved_rows, quantity_req)
                still_needed = quantity_req - units_in(reserved_units)
                extra_units: list = []
                if still_needed > 0:
                    extra_rows = (
                        db.query(SalesStock)
                        .filter(
                            stock_key,
                            SalesStock.status == StockStatus.AVAILABLE,
                            SalesStock.is_active == True,
                            SalesStock.branch_code == invoice_dict['branch_code'],
                        )
                        .order_by(*FEFO_ORDER)
                        .with_for_update(skip_locked=True)
                        .limit(still_needed)
                        .all()
                    )
                    extra_units = take_units(db, extra_rows, still_needed)
                allocated_units = reserved_units + extra_units
                if units_in(allocated_units) < quantity_req:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            f"Only {units_in(allocated_units)} unit(s) of product ID "
                            f"{item_dict['product_id']} are available right now "
                            f"({quantity_req} requested). Another sale may have just "
                            f"taken the remaining stock."
                        ),
                    )
            
            # Update each allocated unit's status based on approval status
            for unit in allocated_units:
                if invoice_dict['approval_status'] == DocumentStatus.COMPLETED:
                    # Cash/Card/Cheque orders - mark as sold immediately
                    unit.status = StockStatus.SOLD
                    unit.is_active = False
                elif invoice_dict['approval_status'] in [DocumentStatus.PENDING_APPROVAL, 'pending_bank_verification']:
                    # Credit orders or bank transfers - reserve stock until approved/verified
                    unit.status = StockStatus.RESERVED
            
            # Calculate line total with item discount
            item_discount_percent = Decimal(str(item_dict.get('discount_percent', 0) or 0))
            _gross_line, item_discount_amount, line_total = line_amounts(item_dict['quantity'], item_dict['selling_price'], item_discount_percent)
            item_dict['discount_percent'] = float(item_discount_percent)
            item_dict['discount_amount'] = float(item_discount_amount)
            item_dict['line_total'] = float(line_total)
            
            # Persist rows. Barcode lines keep their single row; barcode-less
            # lines store one row per allocated unit so every unit is
            # traceable and restorable on approve/cancel/delete/return.
            created_rows: list = []  # (InvoiceItems, SalesStock | None)
            if barcode or not allocated_units:
                item_dict['sales_stock_id'] = allocated_units[0].id if allocated_units else None
                item = InvoiceItems(**item_dict)
                db.add(item)
                db.flush()
                created_rows.append((item, allocated_units[0] if allocated_units else None))
            else:
                for unit in allocated_units:
                    row = dict(item_dict)
                    row['quantity'] = unit.quantity  # 1 per serial unit, the taken qty for a lot
                    row['barcode'] = unit.barcode
                    row['sales_stock_id'] = unit.id
                    _g, _row_disc, _row_total = line_amounts(unit.quantity, item_dict['selling_price'], item_discount_percent)
                    row['discount_amount'] = float(_row_disc)
                    row['line_total'] = float(_row_total)
                    item = InvoiceItems(**row)
                    db.add(item)
                    db.flush()
                    created_rows.append((item, unit))
            
            # Create InvoiceItemsBarcode links for every row backed by a unit
            for item, unit in created_rows:
                if unit is None or not unit.good_received_note_id:
                    continue
                # Get the GRN note number
                from app.modules.purchasing.models import GoodReceivedItems, GoodReceivedNote
                grn = db.query(GoodReceivedNote).filter(
                    GoodReceivedNote.id == unit.good_received_note_id
                ).first()
                
                if grn:
                    # Find the GRN item for this unit (by barcode, or by PO line + batch for a lot)
                    grn_item = find_grn_item(db, grn.good_received_no, unit)
                    
                    if grn_item:
                        barcode_link = InvoiceItemsBarcode(
                            created_date=tz.now(),
                            good_received_items_id=grn_item.id,
                            invoice_items_id=item.id
                        )
                        db.add(barcode_link)
        
        # Create approval record for credit sales orders
        if is_credit_payment:
            approval_remarks = f"Credit sales order pending approval. Amount: Rs. {grand_total:,.2f}"
            if credit_validation:
                warnings = []
                if credit_validation.get("will_exceed_limit"):
                    warnings.append(
                        f"Credit limit exceeded by Rs. {credit_validation.get('excess_amount', 0):,.2f}"
                    )
                if credit_validation.get("overdue_count", 0) > 0:
                    warnings.append(
                        f"{credit_validation.get('overdue_count')} overdue invoice(s)"
                    )
                if warnings:
                    approval_remarks = f"{approval_remarks} | Warning: " + "; ".join(warnings)
            if credit_override_note:
                approval_remarks = f"{approval_remarks} | Warning: {credit_override_note}"
            approval_record = approval_service.create_approval_request(
                db=db,
                approval_type=ApprovalType.SALES_ORDER,
                reference_id=invoice.id,
                reference_no=invoice.invoice_no,
                branch_code=invoice.branch_code,
                requested_by=user_id,
                remarks=approval_remarks,
                approval_group="sales_approvers"
            )
            invoice.approval_id = approval_record.id
            # the pending order already counts as exposure: keep left_credit_amount in step
            db.flush()
            customer_credit_service.refresh_customer_left_credit(db, invoice.customer_id)

        # Record coupon usage if coupon was applied
        if coupon_id and coupon_amount > 0:
            from app.modules.customers.models import CouponUsage, CustomerCuponCodes

            # Lock the coupon row BEFORE re-validating the usage limits so two
            # concurrent invoices for the same coupon can't both pass a limit
            # check that was read before either committed (the earlier
            # validate_coupon() check is only a pre-flight UX check and isn't
            # itself race-safe).
            coupon = db.query(CustomerCuponCodes).filter(
                CustomerCuponCodes.id == coupon_id
            ).with_for_update().first()
            if not coupon:
                raise HTTPException(status_code=400, detail="Coupon not found")

            total_usage = db.query(func.count(CouponUsage.id)).filter(
                CouponUsage.coupon_id == coupon_id
            ).scalar() or 0
            if total_usage >= coupon.limit_by_usage:
                raise HTTPException(status_code=400, detail="Coupon usage limit exceeded")

            customer_usage = db.query(func.count(CouponUsage.id)).filter(
                CouponUsage.coupon_id == coupon_id,
                CouponUsage.customer_id == invoice_data.customer_id,
            ).scalar() or 0
            if customer_usage >= coupon.limit_for_customer:
                raise HTTPException(
                    status_code=400,
                    detail="Coupon usage limit for this customer exceeded",
                )

            # Create usage record
            coupon_usage = CouponUsage(
                coupon_id=coupon_id,
                invoice_id=invoice.id,
                customer_id=invoice_data.customer_id,
                discount_amount=coupon_amount,
                used_date=tz.now()
            )
            db.add(coupon_usage)

            coupon.usage_count = (coupon.usage_count or 0) + 1
            # Auto-deactivate coupon when global usage limit is reached
            if coupon.usage_count >= coupon.limit_by_usage:
                coupon.active = False
        
        # Record voucher redemptions - prioritize multiple vouchers over legacy single voucher
        voucher_redemptions = getattr(invoice_data, 'voucher_redemptions', []) or []
        
        if voucher_redemptions:
            # Multiple vouchers - create usage record for each
            # NOTE: Each voucher is ONE-TIME USE ONLY - always mark as fully_claimed
            from app.modules.customers.models import CustomerGiftVoucher, VoucherUsage
            
            for redemption in voucher_redemptions:
                # Lock the voucher row to prevent race condition
                voucher = db.query(CustomerGiftVoucher).filter(
                    CustomerGiftVoucher.id == redemption.voucher_id
                ).with_for_update().first()
                if not voucher:
                    # The redeemed amount was already subtracted from the
                    # invoice total — silently skipping would record a payment
                    # that never happened.
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Gift voucher {redemption.voucher_id} not found",
                    )
                    
                # Verify voucher hasn't been used already
                if voucher.status != "active":
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Voucher {voucher.barcode_no} has already been used"
                    )
                
                # Verify the voucher has not silently expired (status is only
                # flipped to 'expired' when somebody validates it)
                from dateutil.relativedelta import relativedelta
                voucher_expiry = voucher.date + relativedelta(months=voucher.valid_period_in_months or 12)
                if tz.today() > voucher_expiry:
                    voucher.status = "expired"
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Voucher {voucher.barcode_no} expired on {voucher_expiry}",
                    )
                
                # The redeemed amount can never exceed what the voucher holds
                amount_requested = Decimal(str(redemption.amount_to_redeem))
                if amount_requested > Decimal(str(voucher.balance)) + Decimal("0.01"):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=(
                            f"Voucher {voucher.barcode_no} balance is Rs. {voucher.balance:,.2f}; "
                            f"cannot redeem Rs. {amount_requested:,.2f}"
                        ),
                    )
                
                # Create voucher usage record
                voucher_usage = VoucherUsage(
                    voucher_id=redemption.voucher_id,
                    invoice_id=invoice.id,
                    amount_used=Decimal(str(redemption.amount_to_redeem)),
                    used_date=tz.now()
                )
                db.add(voucher_usage)
                
                # ONE-TIME USE (rule shown on the sales page): the unredeemed remainder is
                # forfeited, and posted to income so 2510 clears by the full voucher balance.
                self._forfeit_voucher_remainder(db, voucher, amount_requested, invoice_data.invoice_no, user_id)
                voucher.balance = Decimal("0")  # Zero out balance
                voucher.status = "fully_claimed"
                voucher.claimed_date = tz.now()
                voucher.claimed_invoice_no = invoice_data.invoice_no
        
        elif gift_voucher_id and gift_voucher_amount > 0:
            # Legacy single voucher (backwards compatibility)
            # NOTE: ONE-TIME USE ONLY - always mark as fully_claimed
            from app.modules.customers.models import CustomerGiftVoucher, VoucherUsage
            
            # Lock the voucher row to prevent race condition
            voucher = db.query(CustomerGiftVoucher).filter(
                CustomerGiftVoucher.id == gift_voucher_id
            ).with_for_update().first()
            if not voucher:
                # The voucher amount was already subtracted from the invoice
                # total; skipping would record a tender that never happened.
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Gift voucher {gift_voucher_id} not found",
                )
            if voucher:
                # Verify voucher hasn't been used already
                if voucher.status != "active":
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Voucher {voucher.barcode_no} has already been used"
                    )
                
                # Verify the voucher has not silently expired
                from dateutil.relativedelta import relativedelta
                voucher_expiry = voucher.date + relativedelta(months=voucher.valid_period_in_months or 12)
                if tz.today() > voucher_expiry:
                    voucher.status = "expired"
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Voucher {voucher.barcode_no} expired on {voucher_expiry}",
                    )
                
                # The redeemed amount can never exceed what the voucher holds
                if gift_voucher_amount > Decimal(str(voucher.balance)) + Decimal("0.01"):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=(
                            f"Voucher {voucher.barcode_no} balance is Rs. {voucher.balance:,.2f}; "
                            f"cannot redeem Rs. {gift_voucher_amount:,.2f}"
                        ),
                    )
                
                # Create voucher usage record
                voucher_usage = VoucherUsage(
                    voucher_id=gift_voucher_id,
                    invoice_id=invoice.id,
                    amount_used=gift_voucher_amount,
                    used_date=tz.now()
                )
                db.add(voucher_usage)
                
                # ONE-TIME USE: the unredeemed remainder is forfeited and posted to income
                self._forfeit_voucher_remainder(db, voucher, gift_voucher_amount, invoice_data.invoice_no, user_id)
                voucher.balance = Decimal("0")  # Zero out balance
                voucher.status = "fully_claimed"
                voucher.claimed_date = tz.now()
                voucher.claimed_invoice_no = invoice_data.invoice_no
        
        # =================================================================
        # Auto-create commission from the sales order (Scenario 17)
        #
        # The agent commission entry is owned by the sales order: the agent is
        # assigned here, so the commission is generated here too. The rate/amount
        # assigned on the order win; otherwise we fall back to the agent's default
        # profile rate. The entry is created whenever an agent is assigned and a
        # positive commission results, and always starts 'pending' (approval gate).
        # =================================================================
        customer_agent_id = getattr(invoice_data, 'customer_agent_id', None)
        if customer_agent_id:
            from app.modules.customers.models import Customer as CustomerModel
            agent = db.query(CustomerModel).filter(
                CustomerModel.id == customer_agent_id,
                CustomerModel.is_customer_agent == True
            ).first()

            if agent:
                from app.modules.customers.commission_models import CustomerAgentCommission as CommissionModel

                order_rate = getattr(invoice_data, 'agent_commission_rate', None)
                order_amount = getattr(invoice_data, 'agent_commission_amount', None)

                # Effective rate: order-assigned rate wins, else agent default.
                effective_rate = None
                if order_rate is not None:
                    effective_rate = Decimal(str(order_rate))
                elif agent.commission_rate:
                    effective_rate = Decimal(str(agent.commission_rate))

                # Resolve the commission amount + type from the order assignment.
                if order_amount is not None and Decimal(str(order_amount)) > 0:
                    commission_type = "AMOUNT"
                    commission_amount = Decimal(str(order_amount))
                    commission_rate = effective_rate  # informational, may be None
                elif effective_rate is not None and effective_rate > 0:
                    commission_type = "PERCENT"
                    commission_rate = effective_rate
                    commission_amount = Decimal(str(grand_total)) * (commission_rate / Decimal("100"))
                else:
                    commission_type = None
                    commission_rate = None
                    commission_amount = Decimal("0")

                if commission_amount > 0:
                    commission = CommissionModel(
                        invoice_id=invoice.id,
                        customer_agent_id=customer_agent_id,
                        represented_customer_id=invoice_data.customer_id,
                        invoice_amount=grand_total,
                        commission_type=commission_type,
                        commission_rate=commission_rate,
                        commission_amount=commission_amount,
                        status=DocumentStatus.PENDING,
                    )
                    db.add(commission)

        
        # =================================================================
        # Scenario 30: Auto-post to General Ledger for paid invoices
        # Cash/Card/Cheque invoices are auto-approved → post immediately
        # Credit/Bank Transfer invoices → post on approval/verification
        # =================================================================
        if invoice_dict.get('approval_status') == DocumentStatus.COMPLETED:
            try:
                from app.modules.sales.accounting_integration import SalesAccountingIntegration
                gl_integration = SalesAccountingIntegration(db)
                gl_integration.post_all_for_invoice(invoice, user_id)
            except Exception as e:
                # GL posting failure should not block the sale
                import logging
                logging.getLogger(__name__).error(
                    f"GL posting failed for invoice {invoice.invoice_no}: {e}"
                )
                record_gl_commit_failure(
                    db,
                    reference_type="Invoice",
                    reference_id=invoice.id,
                    reference_no=invoice.invoice_no,
                    branch_code=invoice.branch_code,
                    transaction_type="Sale",
                    description=f"Sale GL posting failed ({invoice.invoice_no})",
                    error=e,
                    user_id=user_id,
                )
        
        # =================================================================
        # Gap B4: Post customer advance application to GL
        # When an advance is applied, transfer from liability to receivables
        # =================================================================
        if advance_for_gl and advance_deducted > 0:
            try:
                from app.modules.finance.purchase_expense_payroll_gl import PurchaseExpensePayrollGL
                gl_service = PurchaseExpensePayrollGL(db)
                gl_service.post_customer_advance_application_to_gl(
                    invoice, advance_for_gl, advance_deducted, user_id
                )
            except Exception as e:
                import logging
                logging.getLogger(__name__).error(
                    f"GL posting for advance application failed for invoice {invoice.invoice_no}: {e}"
                )
        
        # Update the linked quotation's status to so_created when an SO is created from it
        source_quote_id = getattr(invoice_data, 'source_quote_id', None)
        if source_quote_id:
            try:
                from app.modules.sales.quotation_models import SalesQuote, QuoteStatus as QStatus
                linked_quote = db.query(SalesQuote).filter(SalesQuote.id == source_quote_id).first()
                if linked_quote and linked_quote.status not in [
                    QStatus.SO_CREATED.value,
                    QStatus.COMPLETED.value,
                    QStatus.CANCELLED.value,
                ]:
                    linked_quote.status = QStatus.SO_CREATED.value
            except Exception as e:
                import logging
                logging.getLogger(__name__).warning(f"Failed to update linked quotation status: {e}")

        log_audit(
            db,
            user_id=user_id or 0,
            action="create",
            entity_type="sales_order",
            entity_id=invoice.id,
            changes={"invoice_no": invoice.invoice_no, "status": str(invoice.status)},
        )

        db.commit()
        created = repository.sales_repository.get_by_id(db, invoice.id)
        # Not persisted: change handed back for a cash over-tender (the order and the JE book the payable only).
        created.change_due = float(change_due)
        return created

    def _assert_branch_access(self, db: Session, user_id: Optional[int], branch_code: Optional[str]) -> None:
        """Block an operational mutation when the acting user has no access to
        the target branch. Superusers (and unresolved/system callers) pass.
        Mirrors the API-layer ``validate_branch_access`` so the same rule
        applies to REST and chat-agent callers alike."""
        if not user_id or not branch_code:
            return
        from app.auth.models import User
        user = db.query(User).filter(User.id == user_id).first()
        if not user or user.is_superuser:
            return
        allowed = {b.branch_code for b in user.branches}
        if branch_code not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied to branch: {branch_code}",
            )

    def _recompute_invoice_totals(self, db: Session, invoice) -> None:
        """Recompute subtotal / tax / grand_total / balance_due from the
        invoice's current line items, mirroring the create_invoice pricing
        pipeline but reusing the header's existing tax rate, coupon, discount,
        voucher, credit-note and service-charge amounts (InvoiceUpdate never
        changes those). Runs in the caller's transaction (no commit)."""
        rows = db.query(InvoiceItems).filter(InvoiceItems.invoice_id == invoice.id).all()
        # line_total is already net of each line's own item discount.
        gross_subtotal = money(sum((Decimal(str(r.line_total or 0)) for r in rows), Decimal("0")))

        tax_rate = Decimal(str(invoice.tax_rate or 0))
        if invoice.is_tax_invoice and tax_rate > 0:
            net_subtotal = money(gross_subtotal / (Decimal("1") + tax_rate / Decimal("100")))
        else:
            net_subtotal = money(gross_subtotal)

        coupon_amount = Decimal(str(getattr(invoice, "cupon_amount", 0) or 0))
        after_coupon = money(net_subtotal - coupon_amount)

        discount_percent = Decimal(str(invoice.discount_percent or 0))
        if discount_percent > 0:
            calculated_discount = money(after_coupon * discount_percent / Decimal("100"))
        else:
            calculated_discount = money(Decimal(str(invoice.discount_amount or 0)))
        final_net = money(after_coupon - calculated_discount)
        if final_net < 0:
            final_net = Decimal("0.00")

        tax_amount = money(final_net * tax_rate / Decimal("100")) if tax_rate > 0 else Decimal("0.00")
        after_tax = money(final_net + tax_amount)
        _assert_order_value(after_tax)

        voucher_amount = Decimal(str(invoice.gift_voucher_amount or 0))
        credit_note_amount = Decimal(str(invoice.credit_note_amount or 0))
        service_charge_amount = Decimal(str(invoice.service_charge_amount or 0))
        grand_total = (after_tax - voucher_amount - credit_note_amount + service_charge_amount).quantize(Decimal("0.01"))
        if grand_total < 0:
            grand_total = Decimal("0.00")

        invoice.subtotal = float(final_net)
        invoice.discount_amount = float(calculated_discount)
        invoice.tax_amount = float(tax_amount)
        invoice.grand_total = float(grand_total)
        paid = Decimal(str(invoice.paid_amount or 0))
        invoice.balance_due = float((grand_total - paid).quantize(Decimal("0.01")))

    def _sync_edited_credit(self, db: Session, invoice) -> None:
        """SAL-01/02: after the lines of a pending credit order change, keep credit_amount (and its CreditPayments row)
        equal to the new total minus what was tendered, so the approval journal entry balances, and apply the same
        credit-limit rule as creation when the edit raises the customer's exposure. No commit."""
        is_credit = (invoice.payment_method or "").lower() == "credit" or (invoice.credit_amount or 0) > 0
        if not is_credit:
            return
        grand_total = Decimal(str(invoice.grand_total or 0))
        tendered = Decimal(str(invoice.paid_amount or 0)) + Decimal(str(invoice.bank_transfer_amount or 0))
        if tendered > grand_total + PAYMENT_EPSILON:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"The payments already taken ({float(tendered):.2f}) are more than the new order total ({float(grand_total):.2f}).",
            )
        old_credit = Decimal(str(invoice.credit_amount or 0))
        new_credit = max(grand_total - tendered, Decimal("0")).quantize(Decimal("0.01"))
        invoice.credit_amount = float(new_credit)
        db.flush()

        from app.modules.customers.models import Customer
        customer = db.query(Customer).filter(Customer.id == invoice.customer_id).with_for_update().first()
        if customer is not None and new_credit > old_credit:
            outstanding = customer_credit_service._calculate_outstanding_credit(db, invoice.customer_id)
            limit = Decimal(str(customer.max_credit_limit or 0))
            if outstanding > limit:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Credit limit exceeded. Max: Rs. {limit:,.2f}, New total would be: Rs. {outstanding:,.2f}. "
                        f"Exceeds limit by Rs. {(outstanding - limit):,.2f}"
                    ),
                )
        if invoice.credit_payment_id:
            from app.modules.finance.models import CreditPayments
            credit_payment = db.query(CreditPayments).filter(CreditPayments.id == invoice.credit_payment_id).first()
            if credit_payment is not None:
                credit_payment.amount = float(new_credit)
        customer_credit_service.refresh_customer_left_credit(db, invoice.customer_id)

    def _store_edited_lines(self, db: Session, invoice, items) -> None:
        """Write the new lines of an edited, still-pending order. Each line gets real stock units (the scanned barcode, or the
        next available units of the product), the units are reserved, one row per unit is stored when no barcode was given and
        the GRN barcode links used for warranty and returns are recreated."""
        from app.modules.purchasing.models import GoodReceivedItems, GoodReceivedNote

        for item_data in items:
            row_base = item_data.model_dump()
            row_base["invoice_id"] = invoice.id
            row_base["created_date"] = tz.now()
            barcode = row_base.get("barcode")
            qty = int(row_base["quantity"])

            stock_key = stock_key_filter(db, row_base["product_id"])
            if barcode:
                unit = db.query(SalesStock).filter(
                    SalesStock.barcode == barcode, SalesStock.status == StockStatus.AVAILABLE, stock_key,
                ).with_for_update().first()
                if not unit:
                    raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Barcode {barcode} is no longer available")
                units = [unit]
            else:
                unit_rows = (
                    db.query(SalesStock)
                    .filter(
                        stock_key,
                        SalesStock.status == StockStatus.AVAILABLE,
                        SalesStock.is_active == True,  # noqa: E712
                    )
                    .order_by(*FEFO_ORDER)
                    .with_for_update(skip_locked=True)
                    .limit(qty)
                    .all()
                )
                units = take_units(db, unit_rows, qty)
                if units_in(units) < qty:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Only {units_in(units)} unit(s) of product ID {row_base['product_id']} are available right now ({qty} requested).",
                    )
            for unit in units:
                unit.status = StockStatus.RESERVED

            discount_percent = Decimal(str(row_base.get("discount_percent") or 0))
            price = Decimal(str(row_base["selling_price"]))
            rows = []
            if barcode:
                _g, disc, net_line = line_amounts(qty, price, discount_percent)
                row_base.update(sales_stock_id=units[0].id, discount_percent=float(discount_percent), discount_amount=float(disc), line_total=float(net_line))
                rows.append((InvoiceItems(**row_base), units[0]))
            else:
                for unit in units:
                    r = dict(row_base)
                    _g, row_disc, row_net = line_amounts(unit.quantity, price, discount_percent)
                    r.update(quantity=unit.quantity, barcode=unit.barcode, sales_stock_id=unit.id, discount_percent=float(discount_percent),
                             discount_amount=float(row_disc), line_total=float(row_net))
                    rows.append((InvoiceItems(**r), unit))
            for row, unit in rows:
                db.add(row)
                db.flush()
                grn = db.query(GoodReceivedNote).filter(GoodReceivedNote.id == unit.good_received_note_id).first() if unit.good_received_note_id else None
                grn_item = find_grn_item(db, grn.good_received_no, unit) if grn else None
                if grn_item:
                    db.add(InvoiceItemsBarcode(created_date=tz.now(), good_received_items_id=grn_item.id, invoice_items_id=row.id))

    def update_invoice(self, db: Session, invoice_id: int, invoice_data: schemas.InvoiceUpdate, user_id: int):
        # Lock the invoice row to prevent concurrent edits / double-approval
        invoice = db.query(Invoice).filter(Invoice.id == invoice_id).with_for_update().first()
        if invoice:
            set_stock_reference(db, "sales_order", invoice.id, invoice.invoice_no)
        if not invoice:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found")
        
        # Branch isolation: a user may only edit invoices in their own branch(es).
        self._assert_branch_access(db, user_id, invoice.branch_code)

        if invoice.approval_status in (DocumentStatus.CANCELLED, "rejected"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"A {invoice.approval_status} order cannot be edited.",
            )

        # ── Validate customer is active (if customer is being changed) ──
        update_data_raw = invoice_data.model_dump(exclude_unset=True, exclude={'items'})
        if 'customer_id' in update_data_raw:
            from app.modules.customers.models import Customer
            customer = db.query(Customer).filter(Customer.id == update_data_raw['customer_id']).first()
            if customer and not customer.active:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Customer '{customer.customer_name}' is inactive. Please reactivate the customer before updating the invoice."
                )

        # ── Validate customer agent is active (if agent is being changed) ──
        if 'customer_agent_id' in update_data_raw and update_data_raw['customer_agent_id']:
            from app.modules.customers.models import Customer as CustomerModel
            agent = db.query(CustomerModel).filter(CustomerModel.id == update_data_raw['customer_agent_id']).first()
            if agent and not agent.active:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Customer agent '{agent.customer_name}' is inactive. Please reactivate the agent before updating the invoice."
                )

        # ── Validate products are active (if items are being changed) ──
        if invoice_data.items is not None:
            from app.modules.products.models import Product
            product_ids = [
                item_data.product_id for item_data in invoice_data.items
                if hasattr(item_data, 'product_id') and item_data.product_id
            ]
            if product_ids:
                inactive_products = db.query(Product).filter(
                    Product.id.in_(product_ids), Product.active == False
                ).all()
                if inactive_products:
                    product = inactive_products[0]
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Product '{product.name}' (ID: {product.id}) is inactive. Please reactivate the product before adding it to an invoice."
                    )

        # Track original status for re-approval logic
        was_completed = invoice.approval_status == DocumentStatus.COMPLETED
        
        # Block manual approval via update_invoice - must use Approval Dashboard
        update_data = invoice_data.model_dump(exclude_unset=True, exclude={'items'})
        before_header_values = {field: getattr(invoice, field, None) for field in update_data}
        if update_data.get('approval_status') == DocumentStatus.COMPLETED and invoice.approval_status == DocumentStatus.PENDING_APPROVAL:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Sales orders cannot be manually approved. Please use the Approval Dashboard."
            )
        
        # Handle items update if provided
        if invoice_data.items is not None:
            # A completed/approved invoice has posted GL entries, recorded
            # payments and possibly sale returns tied to its current lines.
            # Silently swapping items would desync the GL and inventory, so
            # editing items is blocked once posted — cancel the order or raise
            # a sale return instead.
            if invoice.approval_status in [DocumentStatus.COMPLETED, DocumentStatus.APPROVED]:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "Items cannot be changed on a completed or approved invoice. "
                        "Cancel the order or create a sale return instead."
                    ),
                )
            if invoice.approval_status not in (DocumentStatus.PENDING_APPROVAL, DocumentStatus.PENDING, DocumentStatus.DRAFT):
                # e.g. a bank transfer awaiting verification: its payment was recorded for the old total
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Items can only be changed while the order is waiting for approval (current status: {invoice.approval_status}).",
                )
            # First, restore stock for existing items (lock rows to prevent concurrent modification)
            existing_items = db.query(InvoiceItems).filter(InvoiceItems.invoice_id == invoice_id).all()
            before_items = [
                {"product_id": i.product_id, "quantity": i.quantity, "unit_price": float(i.selling_price)}
                for i in existing_items
            ]
            _lock_stock_rows(db, existing_items)
            for item in existing_items:
                if item.sales_stock_id:
                    stock_item = db.query(SalesStock).filter(SalesStock.id == item.sales_stock_id).with_for_update().first()
                    if stock_item and stock_item.status in [StockStatus.SOLD, StockStatus.RESERVED]:
                        stock_item.status = StockStatus.AVAILABLE
                        stock_item.is_active = True
            db.flush()   # make the released units visible to the allocation below (the session does not autoflush)
            # Delete existing items and barcode links
            db.query(InvoiceItemsBarcode).filter(
                InvoiceItemsBarcode.invoice_items_id.in_(
                    [item.id for item in existing_items]
                )
            ).delete(synchronize_session=False)
            db.query(InvoiceItems).filter(InvoiceItems.invoice_id == invoice_id).delete()
            
            # Same price floor as at creation: the configured minimum is read from the server, never the payload
            from app.modules.products.repository import minimum_price_repository
            for item_data in invoice_data.items:
                _min_row = minimum_price_repository.get_current_for_product(db, item_data.product_id)
                min_price = Decimal(str(_min_row.minimum_price)) if _min_row else Decimal("0")
                item_data.minimum_selling_price = float(min_price)
                effective = Decimal(str(item_data.selling_price)) * (Decimal("1") - Decimal(str(item_data.discount_percent or 0)) / Decimal("100"))
                if effective < min_price:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Price after discount ({float(effective):.2f}) cannot be less than the minimum price ({min_price}) for product ID {item_data.product_id}",
                    )

            # Allocate real stock units for every line, exactly as creation does, and reserve them
            self._store_edited_lines(db, invoice, invoice_data.items)

        # Check if payment method is being updated to credit - if so, reset approval
        if 'payment_method' in update_data:
            payment_method = update_data['payment_method'].lower()
            is_credit_payment = payment_method == "credit"
            
            if is_credit_payment:
                # Credit payment - requires approval
                update_data['approval'] = False
                update_data['approval_status'] = DocumentStatus.PENDING_APPROVAL
            else:
                # Cash/Card/Cheque/Bank - auto-approved and completed
                update_data['approval'] = True
                update_data['approval_status'] = DocumentStatus.COMPLETED
        
        changed_header_fields = set(update_data.keys())
        item_changes = []
        if invoice_data.items is not None:
            after_items = [
                {"product_id": i.product_id, "quantity": i.quantity, "unit_price": float(i.selling_price)}
                for i in invoice_data.items
            ]
            from app.common.audit import diff_line_items
            item_changes = diff_line_items(before_items, after_items, key_field="product_id")
            if item_changes:
                changed_header_fields.add("items")

        for field, value in update_data.items():
            setattr(invoice, field, value)

        # Items changed → keep the header (subtotal/tax/grand_total/balance_due)
        # in lock-step with the new lines so it never drifts from their sum.
        if invoice_data.items is not None:
            db.flush()
            self._recompute_invoice_totals(db, invoice)
            self._sync_edited_credit(db, invoice)

        changes = diff_changes(before_header_values, update_data)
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
            entity_type="sales_order",
            entity_id=invoice.id,
            changes=changes or {"fields": sorted(changed_header_fields)},
        )

        db.commit()
        db.refresh(invoice)
        
        # If a completed/approved sales order was edited, reset to pending_approval
        if was_completed and ((invoice.payment_method or '').lower() == 'credit' or (invoice.credit_amount or 0) > 0):
            from app.modules.common.models import Approvals
            
            invoice.approval = False
            invoice.approval_status = DocumentStatus.PENDING_APPROVAL
            
            # Reset the existing approval record back to pending
            if invoice.approval_id:
                approval_record = db.query(Approvals).filter(Approvals.id == invoice.approval_id).first()
                if approval_record:
                    approval_record.status = ApprovalStatus.PENDING
                    approval_record.status_changed_by = None
                    approval_record.remark = "Re-approval required: Sales order was edited after approval."
            else:
                # Create a new approval record if one doesn't exist
                approval_record = approval_service.create_approval_request(
                    db=db,
                    approval_type=ApprovalType.SALES_ORDER,
                    reference_id=invoice.id,
                    reference_no=invoice.invoice_no,
                    branch_code=invoice.branch_code,
                    requested_by=user_id,
                    remarks="Re-approval required: Sales order was edited after approval.",
                    approval_group="sales_approvers"
                )
                invoice.approval_id = approval_record.id
            
            # Restore stock to reserved state (lock rows to prevent concurrent modification)
            items = db.query(InvoiceItems).filter(InvoiceItems.invoice_id == invoice_id).all()
            _lock_stock_rows(db, items)
            for item in items:
                if item.sales_stock_id:
                    stock_item = db.query(SalesStock).filter(SalesStock.id == item.sales_stock_id).with_for_update().first()
                    if stock_item and stock_item.status == StockStatus.SOLD:
                        stock_item.status = StockStatus.RESERVED
                        stock_item.is_active = True
            
            db.commit()
        
        return repository.sales_repository.get_by_id(db, invoice.id)
    
    @staticmethod
    def _void_pending_bank_deposits(db: Session, invoice, user_id: Optional[int] = None) -> int:
        """A cancelled / rejected order must not leave its bank deposit open: void every deposit of the order that
        is still pending (not verified, not confirmed). Confirmed deposits are never touched. No commit."""
        from sqlalchemy import or_
        from app.modules.finance.models import BankDeposits as _BankDeposits

        conditions = [_BankDeposits.invoice_no == invoice.invoice_no]
        if invoice.bank_transfer_id:
            conditions.append(_BankDeposits.id == invoice.bank_transfer_id)
        deposits = db.query(_BankDeposits).filter(
            or_(*conditions),
            or_(_BankDeposits.verified == False, _BankDeposits.verified.is_(None)),  # noqa: E712
            or_(_BankDeposits.status == "pending", _BankDeposits.status.is_(None)),
            or_(_BankDeposits.payment_for.is_(None), _BankDeposits.payment_for != "Credit Settlement"),
        ).with_for_update().all()
        for deposit in deposits:
            deposit.status = "rejected"
            deposit.returned = True
            deposit.confirmed_by = user_id
            deposit.confirmed_date = tz.now()
            deposit.remarks = f"{deposit.remarks or ''} | VOIDED: order {invoice.invoice_no} cancelled/rejected".strip(" |")
        return len(deposits)

    @staticmethod
    def _undo_voucher_forfeit(db: Session, voucher, invoice, user_id: int) -> None:
        """The sale is gone, so the remainder forfeited on it is not breakage:
        reverse that journal and give the customer the whole voucher back. A
        later redemption then forfeits (and posts) its own remainder."""
        from app.modules.finance.accounting_models import JournalEntry, JournalEntryLine
        from app.modules.finance.accounting_service import JournalEntryService

        forfeit = db.query(JournalEntry).join(
            JournalEntryLine, JournalEntryLine.journal_entry_id == JournalEntry.id
        ).filter(
            JournalEntryLine.reference_type == "GiftVoucherForfeit",
            JournalEntryLine.reference_id == voucher.id,
            JournalEntry.status == "posted",
        ).first()
        if forfeit:
            JournalEntryService(db).reverse_journal_entry(
                forfeit.id, reversed_by=user_id or 0,
                reason=f"Invoice {invoice.invoice_no} cancelled", commit=False,
            )
        voucher.balance = voucher.amount

    def _release_invoice_instruments(self, db: Session, invoice, user_id: int = 0, for_delete: bool = False):
        """Give back every payment instrument an invoice consumed at creation.

        Called when an invoice is cancelled or deleted so the customer does
        not permanently lose gift-voucher money, coupon allowance or applied
        advance balance — and so no agent commission stays payable for a sale
        that never happened. Runs inside the caller's transaction (no commit).
        """
        from dateutil.relativedelta import relativedelta
        from app.modules.customers.models import (
            CustomerGiftVoucher,
            VoucherUsage,
            CustomerCuponCodes,
            CouponUsage,
            CustomerAdvancePayments,
        )
        from app.modules.customers.commission_models import CustomerAgentCommission

        # ── 1. Gift vouchers: restore balance, re-activate, drop usage rows ──
        voucher_usages = db.query(VoucherUsage).filter(
            VoucherUsage.invoice_id == invoice.id
        ).all()
        for usage in voucher_usages:
            voucher = db.query(CustomerGiftVoucher).filter(
                CustomerGiftVoucher.id == usage.voucher_id
            ).with_for_update().first()
            if voucher:
                restored = Decimal(str(voucher.balance or 0)) + Decimal(str(usage.amount_used or 0))
                voucher.balance = min(restored, Decimal(str(voucher.amount)))
                expiry = voucher.date + relativedelta(months=voucher.valid_period_in_months or 12)
                voucher.status = "active" if tz.today() <= expiry else "expired"
                voucher.claimed_date = None
                voucher.claimed_invoice_no = None
                if voucher.status == "active":
                    self._undo_voucher_forfeit(db, voucher, invoice, user_id)
            db.delete(usage)

        # ── 2. Coupons: free the usage slots ──
        coupon_usages = db.query(CouponUsage).filter(
            CouponUsage.invoice_id == invoice.id
        ).all()
        if coupon_usages:
            for coupon_id in {u.coupon_id for u in coupon_usages}:
                coupon = db.query(CustomerCuponCodes).filter(
                    CustomerCuponCodes.id == coupon_id
                ).with_for_update().first()
                if coupon:
                    rows = sum(1 for u in coupon_usages if u.coupon_id == coupon_id)
                    was_at_limit = (coupon.usage_count or 0) >= (coupon.limit_by_usage or 0)
                    coupon.usage_count = max(0, (coupon.usage_count or 0) - rows)
                    # Re-activate only when the deactivation was certainly the
                    # automatic usage-limit one and the coupon is still in date.
                    if (
                        was_at_limit
                        and not coupon.active
                        and coupon.usage_count < (coupon.limit_by_usage or 0)
                        and coupon.valid_until_date >= tz.today()
                    ):
                        coupon.active = True
            for usage in coupon_usages:
                db.delete(usage)

        # ── 3. Customer advance: restore balance + reverse the GL application ──
        if invoice.customer_advance_payments_id:
            from app.modules.finance.accounting_models import JournalEntry

            # JournalEntry carries no reference columns: the application JE is found by its description marker
            # (written by post_customer_advance_application_to_gl)
            appl_je = db.query(JournalEntry).filter(
                JournalEntry.description.like(
                    f"%CustomerAdvanceApplication InvID: {invoice.id} AdvID: {invoice.customer_advance_payments_id}%"
                ),
            ).first()
            if appl_je:
                applied = Decimal(str(appl_je.total_debit or 0))
                if applied > 0:
                    advance = db.query(CustomerAdvancePayments).filter(
                        CustomerAdvancePayments.id == invoice.customer_advance_payments_id
                    ).with_for_update().first()
                    if advance:
                        advance.applied_amount = max(
                            Decimal("0"),
                            Decimal(str(advance.applied_amount or 0)) - applied,
                        )
                        advance.remaining_amount = (
                            Decimal(str(advance.payment_amount))
                            - Decimal(str(advance.applied_amount))
                        )
                        advance.is_fully_applied = advance.remaining_amount <= 0
                        try:
                            from app.modules.finance.purchase_expense_payroll_gl import PurchaseExpensePayrollGL
                            PurchaseExpensePayrollGL(db).post_customer_advance_application_reversal_to_gl(
                                invoice, advance, applied, user_id
                            )
                        except Exception as gl_err:
                            logger.warning(
                                "Advance application GL reversal failed for invoice %s: %s",
                                invoice.invoice_no, gl_err,
                            )
            else:
                logger.warning(
                    "Invoice %s has an advance link but no application JE; "
                    "cannot determine the applied amount to restore.",
                    invoice.invoice_no,
                )

        # ── 4. Agent commissions: never leave one payable for a dead sale ──
        commissions = db.query(CustomerAgentCommission).filter(
            CustomerAgentCommission.invoice_id == invoice.id
        ).all()
        for commission in commissions:
            if commission.status == "paid":
                if for_delete:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=(
                            "This invoice has a PAID agent commission and cannot be "
                            "deleted. Recover the commission first."
                        ),
                    )
                logger.warning(
                    "Invoice %s cancelled but its agent commission %s is already paid; "
                    "manual recovery required.",
                    invoice.invoice_no, commission.id,
                )
            elif for_delete:
                db.delete(commission)
            else:
                commission.status = "cancelled"

    @staticmethod
    def _lock_approval_first(db: Session, invoice_id: int) -> None:
        """Lock order is always approval row -> invoice row (the approval endpoints
        take the approval lock first); every invoice mutation that also touches the
        approval record takes the locks in the same order to avoid deadlocks."""
        from app.modules.common.models import Approvals

        approval_id = db.query(Invoice.approval_id).filter(Invoice.id == invoice_id).scalar()
        if approval_id:
            db.query(Approvals.id).filter(Approvals.id == approval_id).with_for_update().first()

    @staticmethod
    def _release_source_quote_items(db: Session, invoice, items) -> None:
        """A cancelled / rejected / deleted order gives its quantities back to the quotation lines it was
        created from, so the lines can be converted again and the quotation status follows (a completed
        quotation is reopened). Runs inside the caller's transaction (no commit)."""
        if not invoice.source_quote_id:
            return
        from collections import defaultdict
        from app.modules.sales.quotation_models import SalesQuote, SalesQuoteItem
        from app.modules.sales.quotation_service import sales_quote_service

        to_give = defaultdict(int)
        for it in items:
            to_give[it.product_id] += int(it.quantity or 0)
        quote_items = (
            db.query(SalesQuoteItem)
            .filter(SalesQuoteItem.quote_id == invoice.source_quote_id, SalesQuoteItem.item_status == "so_created")
            .order_by(SalesQuoteItem.id)
            .with_for_update()
            .all()
        )
        for qi in quote_items:
            give = min(to_give.get(qi.product_id, 0), qi.converted_qty or 0)
            if give <= 0:
                continue
            to_give[qi.product_id] -= give
            qi.converted_qty = (qi.converted_qty or 0) - give
            # what is left was ordered from suppliers (PO); nothing left means the line is open again
            qi.item_status = "procurement" if qi.converted_qty > 0 else "pending"
        quote = db.query(SalesQuote).filter(SalesQuote.id == invoice.source_quote_id).first()
        if quote:
            if quote.converted_to_invoice_id == invoice.id:
                quote.converted_to_invoice_id = None
            db.flush()
            db.refresh(quote, attribute_names=["items"])
            sales_quote_service.recompute_quote_status(db, quote)

    def _close_approval_request(self, db: Session, invoice, user_id: Optional[int]) -> None:
        """A cancelled or deleted order must not stay in the approvers' queue."""
        if not invoice.approval_id:
            return
        from app.modules.common.models import Approvals

        record = db.query(Approvals).filter(Approvals.id == invoice.approval_id).first()
        if record and record.status == ApprovalStatus.PENDING:
            record.status = ApprovalStatus.CANCELLED
            record.status_changed_by = user_id
            record.remark = "The sales order was cancelled or deleted."

    def delete_invoice(self, db: Session, invoice_id: int, user_id: Optional[int] = None):
        # Lock the row so two deletes cannot both run (and give a voucher or coupon back twice)
        self._lock_approval_first(db, invoice_id)
        invoice = db.query(Invoice).filter(Invoice.id == invoice_id).with_for_update().first()
        if invoice:
            set_stock_reference(db, "sales_order", invoice.id, invoice.invoice_no)
        if not invoice:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found")
        
        # Branch isolation: only delete invoices in the user's own branch(es).
        self._assert_branch_access(db, user_id, invoice.branch_code)
        
        # Completed/approved invoices have payments, GL postings and possibly
        # sale returns hanging off them — they must never be hard-deleted.
        if invoice.approval_status in [DocumentStatus.COMPLETED, DocumentStatus.APPROVED]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Completed or approved invoices cannot be deleted. "
                    "Cancel the order or create a sale return instead."
                ),
            )
        
        # Give back everything the order consumed (vouchers, coupon allowance,
        # advance balance) and drop its pending commissions before deleting.
        self._release_invoice_instruments(db, invoice, for_delete=True)
        
        # Restore sales stock for items that were sold (lock rows to prevent concurrent modification)
        items = db.query(InvoiceItems).filter(InvoiceItems.invoice_id == invoice_id).all()
        _lock_stock_rows(db, items)
        for item in items:
            if item.sales_stock_id:
                stock_item = db.query(SalesStock).filter(SalesStock.id == item.sales_stock_id).with_for_update().first()
                if stock_item and stock_item.status in (StockStatus.SOLD, StockStatus.RESERVED):
                    # Restore the stock item to available
                    stock_item.status = StockStatus.AVAILABLE
                    stock_item.is_active = True
                    stock_item.reserved_for_quote_item_id = None
        self._release_source_quote_items(db, invoice, items)

        invoice_id_for_log = invoice.id
        invoice_no_for_log = invoice.invoice_no
        self._close_approval_request(db, invoice, user_id)

        # The lines, their barcode links and any card payment rows point at the order: remove them first,
        # and let a quotation that was converted into it be converted again.
        from app.modules.sales.models import InvoiceCardPayment
        from app.modules.sales.quotation_models import SalesQuote

        item_ids = [i.id for i in items]
        if item_ids:
            db.query(InvoiceItemsBarcode).filter(InvoiceItemsBarcode.invoice_items_id.in_(item_ids)).delete(synchronize_session=False)
            db.query(InvoiceItems).filter(InvoiceItems.id.in_(item_ids)).delete(synchronize_session=False)
        db.query(InvoiceCardPayment).filter(InvoiceCardPayment.invoice_id == invoice_id).delete(synchronize_session=False)
        db.query(SalesQuote).filter(SalesQuote.converted_to_invoice_id == invoice_id).update(
            {"converted_to_invoice_id": None}, synchronize_session=False
        )
        db.expire(invoice, ["items"])
        db.delete(invoice)
        db.flush()
        # a bank transfer that was never verified leaves a pending deposit row behind
        db.query(BankDeposits).filter(BankDeposits.invoice_no == invoice_no_for_log, BankDeposits.verified == False).delete(synchronize_session=False)  # noqa: E712

        log_audit(
            db,
            user_id=user_id or 0,
            action="delete",
            entity_type="sales_order",
            entity_id=invoice_id_for_log,
            changes={"invoice_no": invoice_no_for_log},
        )

        db.commit()
        return {"message": "Invoice deleted successfully and stock restored"}

    def approve_invoice(self, db: Session, invoice_id: int, user_id: int):
        """
        Approve a pending credit invoice through the centralized approval system.
        Updates the approval record and changes invoice status to completed.
        """
        # Lock the invoice row to prevent concurrent approval
        self._lock_approval_first(db, invoice_id)
        invoice = db.query(Invoice).filter(Invoice.id == invoice_id).with_for_update().first()
        if invoice:
            set_stock_reference(db, "sales_order", invoice.id, invoice.invoice_no)
        if not invoice:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Invoice with id {invoice_id} not found"
            )
        
        if invoice.approval_status != DocumentStatus.PENDING_APPROVAL:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invoice is already {invoice.approval_status}"
            )
        self._assert_branch_access(db, user_id, invoice.branch_code)
        from app.auth.models import User as _User
        _approver = db.query(_User).filter(_User.id == user_id).first()
        if _approver and not _approver.is_superuser and invoice.created_by and invoice.created_by == user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You cannot approve a sales order you created. Ask another approver.",
            )
        
        # Verify and update approval record
        if invoice.approval_id:
            from app.modules.common.models import Approvals
            approval_record = db.query(Approvals).filter(Approvals.id == invoice.approval_id).first()
            if approval_record:
                if approval_record.status != ApprovalStatus.PENDING:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Approval record is already {approval_record.status}"
                    )
                # Update approval record
                approval_record.status = ApprovalStatus.APPROVED
                approval_record.status_changed_by = user_id
                approval_record.remark = f"Approved by user {user_id} on {tz.now().strftime('%Y-%m-%d %H:%M')}"
        else:
            # Create approval record if missing (for backward compatibility)
            approval_record = approval_service.create_approval_request(
                db=db,
                approval_type=ApprovalType.SALES_ORDER,
                reference_id=invoice.id,
                reference_no=invoice.invoice_no,
                branch_code=invoice.branch_code,
                requested_by=user_id,
                remarks=f"Credit sales order approved. Amount: Rs. {invoice.grand_total:,.2f}",
                approval_group="sales_approvers"
            )
            approval_record.status = ApprovalStatus.APPROVED
            approval_record.status_changed_by = user_id
            invoice.approval_id = approval_record.id
        
        # Update invoice approval status
        invoice.approval = True
        is_credit = (invoice.payment_method or '').lower() == 'credit' or (invoice.credit_amount or 0) > 0
        if is_credit and invoice.balance_due > 0:
            invoice.approval_status = DocumentStatus.APPROVED
        else:
            invoice.approval_status = DocumentStatus.COMPLETED
        
        # Update sales stock status to 'sold' for all items with barcodes
        items = db.query(InvoiceItems).filter(InvoiceItems.invoice_id == invoice_id).all()
        for item in items:
            if item.sales_stock_id:
                # Lock the stock item row before updating
                stock_item = db.query(SalesStock).filter(
                    SalesStock.id == item.sales_stock_id
                ).with_for_update().first()
                if stock_item and stock_item.status == StockStatus.RESERVED:
                    stock_item.status = StockStatus.SOLD
                    stock_item.is_active = False
        
        # Update credit payment status to 'approved' and customer credit balance
        if invoice.credit_payment_id:
            from app.modules.finance.models import CreditPayments
            credit_payment = db.query(CreditPayments).filter(CreditPayments.id == invoice.credit_payment_id).first()
            if credit_payment:
                credit_payment.status = ApprovalStatus.APPROVED
                log_audit(
                    db, user_id=user_id or 0, action="approve",
                    entity_type="credit_payment", entity_id=credit_payment.id,
                    changes={"status": ApprovalStatus.APPROVED},
                )
        
        # Update customer's left_credit_amount for credit sales
        if invoice.credit_amount and invoice.credit_amount > 0:
            customer_credit_service.update_customer_credit_balance(db, invoice.customer_id)
        
        # For credit orders that are approved, automatically mark as completed only if fully settled
        if is_credit and invoice.balance_due > 0:
            invoice.approval_status = DocumentStatus.APPROVED
        else:
            invoice.approval_status = DocumentStatus.COMPLETED
        
        # =================================================================
        # Scenario 30: Auto-post to General Ledger on credit sale approval
        # =================================================================
        try:
            from app.modules.sales.accounting_integration import SalesAccountingIntegration
            gl_integration = SalesAccountingIntegration(db)
            gl_integration.post_all_for_invoice(invoice, user_id)
        except Exception as e:
            import logging
            logging.getLogger(__name__).error(
                f"GL posting failed for approved credit invoice {invoice.invoice_no}: {e}"
            )
            record_gl_commit_failure(
                db,
                reference_type="Invoice",
                reference_id=invoice.id,
                reference_no=invoice.invoice_no,
                branch_code=invoice.branch_code,
                transaction_type="Sale",
                description=f"Credit-sale GL posting failed on approval ({invoice.invoice_no})",
                error=e,
                user_id=user_id,
            )

        log_audit(
            db,
            user_id=user_id or 0,
            action="approve",
            entity_type="sales_order",
            entity_id=invoice.id,
            changes={"status": str(invoice.approval_status)},
        )

        db.commit()
        return repository.sales_repository.get_by_id(db, invoice.id)

    def complete_invoice(self, db: Session, invoice_id: int, user_id: int):
        """
        Mark an approved invoice as completed (e.g., when delivered/paid).
        """
        # Lock the invoice row to prevent concurrent complete/cancel
        invoice = db.query(Invoice).filter(Invoice.id == invoice_id).with_for_update().first()
        if invoice:
            set_stock_reference(db, "sales_order", invoice.id, invoice.invoice_no)
        if not invoice:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found")

        self._assert_branch_access(db, user_id, invoice.branch_code)
        if invoice.approval_status != 'approved':
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Only an approved order can be completed (current status: {invoice.approval_status}). A pending order must be approved first.",
            )
        
        invoice.approval = True
        invoice.approval_status = DocumentStatus.COMPLETED
        
        # Ensure all stock items are marked as sold (lock rows to prevent concurrent modification)
        items = db.query(InvoiceItems).filter(InvoiceItems.invoice_id == invoice_id).all()
        _lock_stock_rows(db, items)
        for item in items:
            if item.sales_stock_id:
                stock_item = db.query(SalesStock).filter(SalesStock.id == item.sales_stock_id).with_for_update().first()
                if stock_item:
                    stock_item.status = StockStatus.SOLD
                    stock_item.is_active = False
        
        # Scenario 30: Auto-post to GL on invoice completion
        try:
            from app.modules.sales.accounting_integration import SalesAccountingIntegration
            gl_integration = SalesAccountingIntegration(db)
            gl_integration.post_all_for_invoice(invoice, user_id)
        except Exception as e:
            import logging
            logging.getLogger(__name__).error(
                f"GL posting failed for completed invoice {invoice.invoice_no}: {e}"
            )
            record_gl_commit_failure(
                db,
                reference_type="Invoice",
                reference_id=invoice.id,
                reference_no=invoice.invoice_no,
                branch_code=invoice.branch_code,
                transaction_type="Sale",
                description=f"Sale GL posting failed on completion ({invoice.invoice_no})",
                error=e,
                user_id=user_id,
            )

        log_audit(
            db,
            user_id=user_id or 0,
            action="complete",
            entity_type="sales_order",
            entity_id=invoice.id,
            changes={"status": str(invoice.approval_status)},
        )

        db.commit()
        return repository.sales_repository.get_by_id(db, invoice.id)

    def cancel_invoice(self, db: Session, invoice_id: int, user_id: int):
        """
        Cancel an invoice and restore stock to available.
        """
        # Lock the invoice row to prevent concurrent cancel / approve race
        self._lock_approval_first(db, invoice_id)
        invoice = db.query(Invoice).filter(Invoice.id == invoice_id).with_for_update().first()
        if invoice:
            set_stock_reference(db, "sales_order", invoice.id, invoice.invoice_no)
        if not invoice:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found")

        # Branch isolation: only act on invoices in the user's own branch(es).
        self._assert_branch_access(db, user_id, invoice.branch_code)

        if invoice.approval_status == DocumentStatus.COMPLETED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot cancel a completed invoice. Please create a sale return instead."
            )
        if invoice.approval_status == DocumentStatus.CANCELLED:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This order is already cancelled.")
        if invoice.approval_status == DocumentStatus.APPROVED:
            # an approved credit order is already in the ledger; cancelling would leave the postings behind
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="An approved order is already posted. Create a sale return instead of cancelling it.",
            )
        
        # Restore sales stock for all items (lock rows to prevent concurrent modification)
        items = db.query(InvoiceItems).filter(InvoiceItems.invoice_id == invoice_id).all()
        _lock_stock_rows(db, items)
        for item in items:
            if item.sales_stock_id:
                stock_item = db.query(SalesStock).filter(SalesStock.id == item.sales_stock_id).with_for_update().first()
                if stock_item:
                    stock_item.status = StockStatus.AVAILABLE
                    stock_item.is_active = True
                    stock_item.reserved_for_quote_item_id = None
        self._release_source_quote_items(db, invoice, items)

        # Cancel/void the credit payment record if exists
        if invoice.credit_payment_id:
            from app.modules.finance.models import CreditPayments
            credit_payment = db.query(CreditPayments).filter(CreditPayments.id == invoice.credit_payment_id).first()
            if credit_payment:
                credit_payment.status = DocumentStatus.CANCELLED
                log_audit(
                    db, user_id=user_id or 0, action="cancel",
                    entity_type="credit_payment", entity_id=credit_payment.id,
                    changes={"status": DocumentStatus.CANCELLED},
                )
        
        # Give back everything the order consumed: gift vouchers, coupon
        # allowance and applied advance balance — and cancel its pending
        # agent commissions so nothing stays payable for a dead sale.
        self._release_invoice_instruments(db, invoice, user_id=user_id)
        # H10: the order's pending bank deposit dies with it
        self._void_pending_bank_deposits(db, invoice, user_id)

        # M4: a cancelled order owes nothing and holds no credit; the original amounts stay in the audit trail
        had_credit = bool(invoice.credit_amount and invoice.credit_amount > 0)
        original_amounts = {
            "credit_amount": str(invoice.credit_amount or 0),
            "balance_due": str(invoice.balance_due or 0),
            "paid_amount": str(invoice.paid_amount or 0),
            "payment_status": str(invoice.payment_status),
        }
        invoice.status = False
        invoice.approval_status = DocumentStatus.CANCELLED
        invoice.balance_due = 0
        invoice.credit_amount = 0
        invoice.payment_status = PaymentStatus.CANCELLED
        # A transfer still awaiting verification must leave the verify queue with the order.
        if invoice.bank_transfer_status == "pending_verification":
            invoice.bank_transfer_status = "rejected"
            invoice.bank_transfer_verified_by = user_id
            invoice.bank_transfer_verified_date = tz.now()
            invoice.bank_transfer_rejection_reason = "Order cancelled"
        self._close_approval_request(db, invoice, user_id)

        log_audit(
            db,
            user_id=user_id or 0,
            action="cancel",
            entity_type="sales_order",
            entity_id=invoice.id,
            changes={"status": str(invoice.approval_status), "before_cancel": original_amounts},
        )

        db.commit()

        # Restore customer credit balance (recalculate left_credit_amount)
        if had_credit:
            customer_credit_service.update_customer_credit_balance(db, invoice.customer_id)
        
        return repository.sales_repository.get_by_id(db, invoice.id)
    
    def reject_invoice(self, db: Session, invoice_id: int, user_id: int, reason: str):
        """An approver turns a pending order down: stock and instruments go back, the order is cancelled and the
        reason stays on the approval request and in the audit trail."""
        self._lock_approval_first(db, invoice_id)
        invoice = db.query(Invoice).filter(Invoice.id == invoice_id).with_for_update().first()
        if invoice:
            set_stock_reference(db, "sales_order", invoice.id, invoice.invoice_no)
        if not invoice:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found")
        if invoice.approval_status != DocumentStatus.PENDING_APPROVAL:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Only an order waiting for approval can be rejected (current status: {invoice.approval_status}).",
            )
        result = self.cancel_invoice(db, invoice_id, user_id)
        if invoice.approval_id:
            from app.modules.common.models import Approvals

            record = db.query(Approvals).filter(Approvals.id == invoice.approval_id).first()
            if record:
                record.status = ApprovalStatus.REJECTED
                record.status_changed_by = user_id
                record.remark = reason
        log_audit(
            db,
            user_id=user_id or 0,
            action="reject",
            entity_type="sales_order",
            entity_id=invoice_id,
            changes={"reason": reason},
        )
        db.commit()
        return result

    def get_sale_return(self, db: Session, return_id: int):
        sale_return = db.query(SaleReturn).filter(SaleReturn.id == return_id).first()
        if not sale_return:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Sale return not found"
            )
        return sale_return
    
    def get_sale_return_with_items(self, db: Session, return_id: int):
        """Get sale return with items and all related data"""
        sale_return = db.query(SaleReturn).filter(SaleReturn.id == return_id).first()
        if not sale_return:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Sale return not found"
            )
        return sale_return
    
    @staticmethod
    def _cum_share(total: Decimal, units: int, qty: int) -> Decimal:
        """Cumulative share of ``total`` for the first ``units`` of ``qty`` units
        (half-up, 2dp). Slices are differences of cumulative shares, so the
        slices of one line always add up to the line exactly."""
        if qty <= 0:
            return Decimal("0.00")
        if units >= qty:
            return total
        return (total * units / qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    def _invoice_item_return_values(self, db: Session, invoice) -> dict:
        """Per invoice line: qty, recognised net revenue and tax.

        net = line value after the line discount (and, for tax-inclusive
        prices, with the tax taken out), scaled by the invoice-level factor
        invoice.subtotal / sum(lines) which carries the header discount and
        coupon proportionally. tax = net x invoice tax rate. Rounding residue
        vs. the invoice header (subtotal / tax_amount) goes to the last line, so
        the lines always add up to what was recognised.
        """
        cent = Decimal("0.01")
        rows = (
            db.query(InvoiceItems)
            .filter(InvoiceItems.invoice_id == invoice.id)
            .order_by(InvoiceItems.id)
            .all()
        )
        if not rows:
            return {}
        rate = Decimal(str(invoice.tax_rate or 0)) / Decimal("100")
        inclusive = bool(invoice.is_tax_invoice) and rate > 0

        pre = {}
        for r in rows:
            line = Decimal(str(r.line_total or 0))
            if line <= 0:
                gross = Decimal(str(r.selling_price or 0)) * Decimal(str(r.quantity or 0))
                line = gross * (Decimal("1") - Decimal(str(r.discount_percent or 0)) / Decimal("100"))
            pre[r.id] = line / (Decimal("1") + rate) if inclusive else line
        sum_pre = sum(pre.values(), Decimal("0"))
        target_net = Decimal(str(invoice.subtotal or 0))
        factor = (target_net / sum_pre) if sum_pre > 0 else Decimal("0")

        nets = {r.id: (pre[r.id] * factor).quantize(cent, rounding=ROUND_HALF_UP) for r in rows}
        nets[rows[-1].id] += target_net - sum(nets.values(), Decimal("0"))
        taxes = {r.id: (nets[r.id] * rate).quantize(cent, rounding=ROUND_HALF_UP) for r in rows}
        target_tax = Decimal(str(invoice.tax_amount or 0))
        taxes[rows[-1].id] += target_tax - sum(taxes.values(), Decimal("0"))

        return {
            r.id: {"qty": int(r.quantity or 0), "net": nets[r.id], "tax": taxes[r.id]}
            for r in rows
        }

    def create_sale_return(self, db: Session, sale_return_data: schemas.SaleReturnCreate, user_id: int = None):
        """
        Create a new sale return with full validation and processing.
        
        Process:
        1. Validate invoice exists and is completed
        2. Validate items match invoice items (barcode/product)
        3. Calculate return totals
        4. Create sale return record
        5. Create sale return items
        """
        # ── Validate branch is active ──
        from app.common.branch_validation import validate_branch_is_active
        validate_branch_is_active(db, sale_return_data.branch_code)

        # Branch isolation: only create returns in the user's own branch(es).
        self._assert_branch_access(db, user_id, sale_return_data.branch_code)

        # Get and validate the original invoice (row lock serialises concurrent
        # returns so the over-return guards below see each other's rows)
        invoice = db.query(Invoice).filter(Invoice.id == sale_return_data.invoice_id).with_for_update().first()
        if not invoice:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Original invoice not found"
            )

        if invoice.approval_status not in ['completed', 'approved']:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot create return for invoice with status: {invoice.approval_status}"
            )

        # SAL-07: a return is booked in the branch that made the sale (its refund, stock and GL belong there), and the
        # caller must have access to that branch - the same rule as every other invoice action.
        if sale_return_data.branch_code != invoice.branch_code:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"A return is booked in the invoice's branch ({invoice.branch_code}), not {sale_return_data.branch_code}.",
            )
        self._assert_branch_access(db, user_id, invoice.branch_code)
        # SAL-12: a return without items has nothing to refund or restock
        if not sale_return_data.items:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="A sale return needs at least one item.")
        from app.modules.common.models import Locations
        _loc_branch = db.query(Locations.branch_code).filter(Locations.id == sale_return_data.good_received_locations_id).scalar()
        if _loc_branch is None or _loc_branch != invoice.branch_code:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"The receiving location must be a stock location of branch {invoice.branch_code}.",
            )
        
        # ── Over-return guards: what has already been returned on this invoice? ──
        active_return_filter = SaleReturn.status.notin_(
            [DocumentStatus.REJECTED, DocumentStatus.CANCELLED]
        )
        prior_refunds = db.query(
            func.coalesce(func.sum(SaleReturn.total_refund), 0)
        ).filter(
            SaleReturn.invoice_id == invoice.id,
            active_return_filter,
        ).scalar() or 0

        prior_item_rows = (
            db.query(
                SaleReturnItems.invoice_item_id,
                func.coalesce(func.sum(SaleReturnItems.quantity), 0),
            )
            .join(SaleReturn, SaleReturn.id == SaleReturnItems.sale_return_id)
            .filter(
                SaleReturn.invoice_id == invoice.id,
                active_return_filter,
                SaleReturnItems.invoice_item_id.isnot(None),
            )
            .group_by(SaleReturnItems.invoice_item_id)
            .all()
        )
        already_returned_qty = {row[0]: int(row[1]) for row in prior_item_rows}

        prior_barcodes = {
            bc
            for (bc,) in db.query(SaleReturnItems.barcode)
            .join(SaleReturn, SaleReturn.id == SaleReturnItems.sale_return_id)
            .filter(
                SaleReturn.invoice_id == invoice.id,
                active_return_filter,
                SaleReturnItems.barcode.isnot(None),
            )
            .all()
        }

        # Validate each return item
        subtotal = Decimal("0")
        tax_refund = Decimal("0")
        item_values = self._invoice_item_return_values(db, invoice)
        validated_items = []
        requested_qty_by_item: dict = {}
        seen_request_barcodes: set = set()
        
        for item_data in sale_return_data.items:
            # Find the original invoice item
            invoice_item = None
            sales_stock = None
            
            if item_data.invoice_item_id:
                invoice_item = db.query(InvoiceItems).filter(
                    InvoiceItems.id == item_data.invoice_item_id,
                    InvoiceItems.invoice_id == invoice.id
                ).first()
            elif item_data.barcode:
                # Find by barcode: the invoice line that sold this stock unit, else the line carrying the barcode
                _bc_stock = db.query(SalesStock).filter(SalesStock.barcode == item_data.barcode).first()
                if _bc_stock:
                    invoice_item = db.query(InvoiceItems).filter(
                        InvoiceItems.invoice_id == invoice.id,
                        InvoiceItems.sales_stock_id == _bc_stock.id
                    ).first()
                if not invoice_item:
                    invoice_item = db.query(InvoiceItems).filter(
                        InvoiceItems.invoice_id == invoice.id,
                        InvoiceItems.barcode == item_data.barcode
                    ).first()

            # ── The item must actually belong to the invoice being returned ──
            identifier = item_data.barcode or f"invoice item #{item_data.invoice_item_id}"
            if invoice_item is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Item '{identifier}' was not sold on invoice "
                        f"{invoice.invoice_no} and cannot be returned against it."
                    ),
                )
            # SAL-11: the unit restocked is always the one the invoice line sold, and a barcode sent with the line
            # must be that unit's barcode (a foreign barcode would put the wrong unit back on the shelf)
            if invoice_item.sales_stock_id:
                sales_stock = db.query(SalesStock).filter(SalesStock.id == invoice_item.sales_stock_id).first()
            elif item_data.barcode and item_data.barcode == invoice_item.barcode:
                sales_stock = db.query(SalesStock).filter(SalesStock.barcode == item_data.barcode).first()
            if item_data.barcode and item_data.barcode not in {invoice_item.barcode, getattr(sales_stock, "barcode", None)}:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Item '{item_data.barcode}' was not sold on invoice "
                        f"{invoice.invoice_no} and cannot be returned against it."
                    ),
                )
            product_name = getattr(invoice_item.product, "name", None)
            if product_name:
                identifier = f"{product_name} ({item_data.barcode})" if item_data.barcode else product_name

            # ── Barcode-tracked units are one-of-a-kind: no duplicates, no re-returns ──
            if item_data.barcode:
                if item_data.barcode in seen_request_barcodes:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Barcode '{item_data.barcode}' appears more than once in this return.",
                    )
                seen_request_barcodes.add(item_data.barcode)
                if item_data.barcode in prior_barcodes:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Barcode '{item_data.barcode}' has already been returned for this invoice.",
                    )

            # Calculate return price (use sold price if not specified)
            return_price = Decimal(str(
                item_data.return_price if item_data.return_price is not None else item_data.sold_price
            ))
            quantity = item_data.quantity

            # ── Refund price can never exceed what the customer actually paid ──
            sold_unit_price = Decimal(str(invoice_item.selling_price))
            if return_price > sold_unit_price + Decimal("0.01"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Return price (Rs. {return_price:,.2f}) for '{identifier}' exceeds "
                        f"its sold price (Rs. {sold_unit_price:,.2f})."
                    ),
                )

            # ── Quantity cap: sold − already returned − already in this request ──
            prior_qty = already_returned_qty.get(invoice_item.id, 0)
            pending_qty = requested_qty_by_item.get(invoice_item.id, 0)
            if prior_qty + pending_qty + quantity > (invoice_item.quantity or 0):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Cannot return {quantity} of '{identifier}': sold {invoice_item.quantity}, "
                        f"already returned {prior_qty + pending_qty}."
                    ),
                )
            requested_qty_by_item[invoice_item.id] = pending_qty + quantity

            # ── Refund value = what was actually recognised for these units ──
            # net of the line discount and the proportional header discount /
            # coupon, plus the tax that belongs to them (exclusive: on top,
            # inclusive: the part already inside the price). The cumulative
            # split guarantees the sum of all returns equals the line exactly.
            iv = item_values.get(invoice_item.id)
            if iv is None or not iv["qty"]:
                slice_net = Decimal("0")
                slice_tax = Decimal("0")
            else:
                done = prior_qty + pending_qty
                slice_net = (
                    self._cum_share(iv["net"], done + quantity, iv["qty"])
                    - self._cum_share(iv["net"], done, iv["qty"])
                )
                slice_tax = (
                    self._cum_share(iv["tax"], done + quantity, iv["qty"])
                    - self._cum_share(iv["tax"], done, iv["qty"])
                )
            # An explicit lower return price (e.g. a deduction) scales the refund down.
            if sold_unit_price > 0 and return_price < sold_unit_price - Decimal("0.005"):
                ratio = return_price / sold_unit_price
                slice_net = (slice_net * ratio).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                slice_tax = (slice_tax * ratio).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

            validated_items.append({
                'item_data': item_data,
                'invoice_item': invoice_item,
                'sales_stock': sales_stock,
                'return_price': (slice_net / quantity).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if quantity else return_price,
                'quantity': quantity,
                'product_id': invoice_item.product_id if invoice_item else (sales_stock.product_id if sales_stock else None)
            })

            subtotal += slice_net
            tax_refund += slice_tax

        total_refund = subtotal + tax_refund
        
        # ── Cumulative refunds may never exceed the invoice's goods value ──
        # (subtotal + tax — independent of HOW it was paid: cash, voucher,
        #  credit note or advance)
        invoice_goods_value = Decimal(str(invoice.subtotal or 0)) + Decimal(str(invoice.tax_amount or 0))
        if Decimal(str(prior_refunds)) + total_refund > invoice_goods_value + Decimal("0.01"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Total refunds (Rs. {Decimal(str(prior_refunds)) + total_refund:,.2f}) would exceed "
                    f"the invoice value (Rs. {invoice_goods_value:,.2f}). "
                    f"Already refunded: Rs. {Decimal(str(prior_refunds)):,.2f}."
                ),
            )
        
        # Create sale return record
        return_dict = sale_return_data.model_dump(exclude={'items'})
        branch_code = sale_return_data.branch_code or invoice.branch_code or "HQ"
        return_dict['sale_return_no'] = self._get_next_sale_return_number(db, branch_code)
        return_dict['added_date'] = tz.today()
        return_dict['cheque_date'] = tz.today()
        return_dict['status'] = DocumentStatus.PENDING
        return_dict['subtotal'] = float(subtotal)
        return_dict['tax_refund'] = float(tax_refund)
        return_dict['total_refund'] = float(total_refund)
        return_dict['refund_status'] = DocumentStatus.PENDING
        return_dict['refund_amount'] = 0
        return_dict['created_by'] = user_id
        
        sale_return = SaleReturn(**return_dict)
        db.add(sale_return)
        db.flush()
        
        # Create sale return items
        for validated in validated_items:
            item_data = validated['item_data']
            item_dict = {
                'barcode': item_data.barcode,
                'return_price': float(validated['return_price']),
                'sold_price': item_data.sold_price,
                'branch_code': invoice.branch_code,
                'sale_return_id': sale_return.id,
                'added_date': tz.now(),
                'invoice_item_id': item_data.invoice_item_id or (validated['invoice_item'].id if validated['invoice_item'] else None),
                'sales_stock_id': validated['sales_stock'].id if validated['sales_stock'] else None,
                'product_id': validated['product_id'],
                'quantity': validated['quantity'],
                'condition': item_data.condition,
                'restockable': item_data.restockable,
                'restocked': False
            }
            item = SaleReturnItems(**item_dict)
            db.add(item)
        
        # Create approval record for sale return
        approval_record = approval_service.create_approval_request(
            db=db,
            approval_type=ApprovalType.SALE_RETURN,
            reference_id=sale_return.id,
            reference_no=sale_return.sale_return_no,
            branch_code=sale_return.branch_code,
            requested_by=user_id,
            remarks=f"Sale return pending approval. Refund amount: Rs. {total_refund:,.2f}",
            approval_group="sales_approvers"
        )
        sale_return.approval_id = approval_record.id

        log_audit(
            db,
            user_id=user_id or 0,
            action="create",
            entity_type="sale_return",
            entity_id=sale_return.id,
            changes={"return_no": sale_return.sale_return_no},
        )

        db.commit()
        db.refresh(sale_return)
        return sale_return

    @staticmethod
    def _first_branch_location(db: Session, branch_code: str) -> Optional[int]:
        from app.modules.common.models import Locations
        return db.query(Locations.id).filter(Locations.branch_code == branch_code).order_by(Locations.id).limit(1).scalar()

    def create_full_invoice_return(
        self,
        db: Session,
        invoice_id: int,
        payment_method: str,
        return_reason: str = None,
        remark: str = None,
        good_received_locations_id: int = None,
        user_id: int = None,
    ):
        """Create a sale return covering every not-yet-returned unit on an invoice.

        One-click "Return Invoice" / cancel-entire-invoice convenience. It assembles
        a full-quantity ``SaleReturnCreate`` for all remaining items and runs it
        through the standard ``create_sale_return`` path, so the same over-return
        guards, maker-checker approval and reversing GL/cashbook postings apply on
        processing. Returns the pending ``SaleReturn``.
        """
        invoice = db.query(Invoice).filter(Invoice.id == invoice_id).first()
        if not invoice:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Invoice not found",
            )

        if invoice.approval_status not in ['completed', 'approved']:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Cannot return an invoice with status '{invoice.approval_status}'. "
                    f"Pending/unapproved orders should be cancelled instead."
                ),
            )

        # How much of each line has already been returned (ignore rejected/cancelled)?
        active_return_filter = SaleReturn.status.notin_(
            [DocumentStatus.REJECTED, DocumentStatus.CANCELLED]
        )
        prior_rows = (
            db.query(
                SaleReturnItems.invoice_item_id,
                func.coalesce(func.sum(SaleReturnItems.quantity), 0),
            )
            .join(SaleReturn, SaleReturn.id == SaleReturnItems.sale_return_id)
            .filter(
                SaleReturn.invoice_id == invoice.id,
                active_return_filter,
                SaleReturnItems.invoice_item_id.isnot(None),
            )
            .group_by(SaleReturnItems.invoice_item_id)
            .all()
        )
        already_returned = {row[0]: int(row[1]) for row in prior_rows}

        items = db.query(InvoiceItems).filter(
            InvoiceItems.invoice_id == invoice.id
        ).all()

        return_items = []
        resolved_location = good_received_locations_id
        for inv_item in items:
            remaining = (inv_item.quantity or 0) - already_returned.get(inv_item.id, 0)
            if remaining <= 0:
                continue

            barcode = inv_item.barcode
            if (not barcode or resolved_location is None) and inv_item.sales_stock_id:
                stock = db.query(SalesStock).filter(
                    SalesStock.id == inv_item.sales_stock_id
                ).first()
                if stock:
                    if not barcode:
                        barcode = stock.barcode
                    if resolved_location is None and getattr(stock, "location_id", None):
                        resolved_location = stock.location_id

            return_items.append(
                schemas.SaleReturnItemCreate(
                    barcode=barcode or "",
                    return_price=float(inv_item.selling_price or 0),
                    sold_price=float(inv_item.selling_price or 0),
                    branch_code=invoice.branch_code,
                    invoice_item_id=inv_item.id,
                    product_id=inv_item.product_id,
                    quantity=remaining,
                    condition="good",
                    restockable=True,
                )
            )

        if not return_items:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This invoice has already been fully returned.",
            )

        sale_return_data = schemas.SaleReturnCreate(
            branch_code=invoice.branch_code,
            invoice_id=invoice.id,
            good_received_locations_id=resolved_location or self._first_branch_location(db, invoice.branch_code) or 1,
            payment_method=payment_method,
            remark=remark or f"Full invoice return for {invoice.invoice_no}",
            return_reason=return_reason or "customer_changed_mind",
            items=return_items,
        )
        return self.create_sale_return(db, sale_return_data, user_id=user_id)
    
    def approve_sale_return(self, db: Session, return_id: int, user_id: int):
        """
        Approve a pending sale return through the centralized approval system.
        """
        # Lock the sale_return row to prevent concurrent double-approval
        sale_return = db.query(SaleReturn).filter(SaleReturn.id == return_id).with_for_update().first()
        if not sale_return:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Sale return not found")

        if sale_return.status != DocumentStatus.PENDING:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Sale return is already {sale_return.status}"
            )
        from app.auth.models import User as _User
        _approver = db.query(_User).filter(_User.id == user_id).first()
        if _approver and not _approver.is_superuser and sale_return.created_by and sale_return.created_by == user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You cannot approve a return you created",
            )
        
        # Update approval record
        if sale_return.approval_id:
            from app.modules.common.models import Approvals
            approval_record = db.query(Approvals).filter(Approvals.id == sale_return.approval_id).first()
            if approval_record:
                if approval_record.status != ApprovalStatus.PENDING:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Approval record is already {approval_record.status}"
                    )
                approval_record.status = ApprovalStatus.APPROVED
                approval_record.status_changed_by = user_id
                approval_record.remark = f"Approved by user {user_id} on {tz.now().strftime('%Y-%m-%d %H:%M')}"
        else:
            # Create approval record if missing (backward compatibility)
            approval_record = approval_service.create_approval_request(
                db=db,
                approval_type=ApprovalType.SALE_RETURN,
                reference_id=sale_return.id,
                reference_no=sale_return.sale_return_no,
                branch_code=sale_return.branch_code,
                requested_by=user_id,
                remarks=f"Sale return approved.",
                approval_group="sales_approvers"
            )
            approval_record.status = ApprovalStatus.APPROVED
            approval_record.status_changed_by = user_id
            sale_return.approval_id = approval_record.id
        
        sale_return.status = DocumentStatus.APPROVED
        sale_return.approved_by = user_id

        log_audit(
            db,
            user_id=user_id or 0,
            action="approve",
            entity_type="sale_return",
            entity_id=sale_return.id,
            changes={"status": str(sale_return.status)},
        )

        db.commit()
        db.refresh(sale_return)
        return sale_return

    def reject_sale_return(self, db: Session, return_id: int, user_id: int, reason: str = None):
        """
        Reject a pending sale return through the centralized approval system.
        """
        # Lock the sale_return row to prevent concurrent approve/reject race
        sale_return = db.query(SaleReturn).filter(SaleReturn.id == return_id).with_for_update().first()
        if not sale_return:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Sale return not found")

        if sale_return.status not in ['pending', 'approved']:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot reject sale return with status: {sale_return.status}"
            )
        
        # Update approval record
        if sale_return.approval_id:
            from app.modules.common.models import Approvals
            approval_record = db.query(Approvals).filter(Approvals.id == sale_return.approval_id).first()
            if approval_record:
                approval_record.status = ApprovalStatus.REJECTED
                approval_record.status_changed_by = user_id
                approval_record.remark = reason or f"Rejected by user {user_id}"
        
        sale_return.status = DocumentStatus.REJECTED
        if reason:
            sale_return.remark = f"{sale_return.remark or ''} | Rejected: {reason}".strip(' |')

        log_audit(
            db,
            user_id=user_id or 0,
            action="reject",
            entity_type="sale_return",
            entity_id=sale_return.id,
            changes={"status": str(sale_return.status), "reason": reason},
        )

        db.commit()
        db.refresh(sale_return)
        return sale_return

    def process_sale_return(self, db: Session, return_id: int, user_id: int):
        """
        Process an approved sale return:
        1. Restore stock for restockable items
        2. Create credit note or process refund
        3. Update invoice payment status if needed
        4. Mark return as processed
        """
        # Lock the sale_return row first to prevent double-processing
        sale_return = db.query(SaleReturn).filter(SaleReturn.id == return_id).with_for_update().first()
        if sale_return:
            set_stock_reference(db, "sale_return", sale_return.id, sale_return.sale_return_no)
        if not sale_return:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Sale return not found")

        if sale_return.status != DocumentStatus.APPROVED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Only approved sale returns can be processed (current status: {sale_return.status}). "
                    f"Approve it via the Approvals dashboard first."
                ),
            )

        # Lock the original invoice to prevent concurrent payment updates
        invoice = db.query(Invoice).filter(Invoice.id == sale_return.invoice_id).with_for_update().first()
        if not invoice:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Original invoice not found"
            )
        
        items_restocked = 0
        items_to_company_assets = 0
        
        # Process each return item
        for item in sale_return.items:
            if item.restockable and item.condition == 'good':
                # Restore the physical unit to AVAILABLE. Prefer the linked
                # stock id, then fall back to the barcode, so a restockable
                # item is never silently left un-restocked.
                stock = None
                if item.sales_stock_id:
                    stock = db.query(SalesStock).filter(
                        SalesStock.id == item.sales_stock_id
                    ).with_for_update().first()
                if (stock is None or stock.status != StockStatus.SOLD) and item.barcode:
                    stock = db.query(SalesStock).filter(
                        SalesStock.barcode == item.barcode
                    ).with_for_update().first()
                if stock and stock.status == StockStatus.SOLD:
                    # Partial return of a batch/none lot: only the returned
                    # units go back to available, the rest stay sold.
                    if not stock.barcode and 0 < item.quantity < stock.quantity:
                        stock = split_lot(db, stock, item.quantity)
                    # Back in stock at the cost the sale's COGS took it out at (re-averages a
                    # weighted-average item at that cost; see inventory/costing.py)
                    sold_cost = item.invoice_item.unit_cost if getattr(item, "invoice_item", None) else None
                    if sold_cost is not None:
                        stock.unit_cost = sold_cost
                    stock.status = StockStatus.AVAILABLE
                    stock.is_active = True
                    stock.returned_date = tz.now()
                    item.restocked = True
                    items_restocked += item.quantity
                else:
                    logger.warning(
                        "Sale return %s: restockable item %s (barcode=%s, stock_id=%s) "
                        "could not be matched to a SOLD stock unit; not restocked.",
                        sale_return.sale_return_no, item.id, item.barcode, item.sales_stock_id,
                    )
            elif not item.barcode and item.sales_stock_id:
                # Non-restockable batch/none units: company assets are
                # serial-only, so just take the returned units out of stock.
                lot = db.query(SalesStock).filter(
                    SalesStock.id == item.sales_stock_id
                ).with_for_update().first()
                if lot and lot.status == StockStatus.SOLD:
                    part = split_lot(db, lot, min(item.quantity, lot.quantity))
                    part.status = StockStatus.RETURNED
                    part.is_active = False
                    part.returned_date = tz.now()
            else:
                # Non-restockable items → save to company assets
                from app.modules.inventory.models import CompanyAssets
                from app.modules.products.models import Product
                
                # Determine product info
                product = None
                product_id = item.product_id
                if product_id:
                    product = db.query(Product).filter(Product.id == product_id).first()
                elif item.barcode:
                    # Try to find product from sales stock
                    stock = db.query(SalesStock).filter(SalesStock.barcode == item.barcode).first()
                    if stock:
                        product_id = stock.product_id
                        product = db.query(Product).filter(Product.id == stock.product_id).first()
                
                # Build return reason description
                condition_label = item.condition or "unknown"
                return_reason = sale_return.return_reason or "Not specified"
                reason_desc = f"{return_reason} - Condition: {condition_label}"
                
                # Generate inventory number
                inv_no = f"CA-SR-{sale_return.sale_return_no}-{item.id}"
                item_name = product.name if product else f"Returned Item ({item.barcode})"
                
                # Check if barcode already exists in company assets
                existing_asset = db.query(CompanyAssets).filter(
                    CompanyAssets.barcode == item.barcode
                ).first() if item.barcode else None
                
                if not existing_asset:
                    asset = CompanyAssets(
                        product_id=product_id,
                        inventory_no=inv_no,
                        item=item_name,
                        description=reason_desc,
                        branch_code=item.branch_code or sale_return.branch_code,
                        barcode=item.barcode,
                        status="returned",
                        return_reason=reason_desc,
                        sale_return_id=sale_return.id,
                        source="sale_return",
                        added_date=tz.now(),
                    )
                    db.add(asset)
                    items_to_company_assets += 1
                    
                    # Mark the sales stock item as no longer active
                    if item.barcode:
                        stock = db.query(SalesStock).filter(
                            SalesStock.barcode == item.barcode
                        ).with_for_update().first()
                        if stock:
                            stock.status = StockStatus.RETURNED
                            stock.is_active = False
                            stock.returned_date = tz.now()
        
        # Handle refund based on payment method
        refund_reference = None
        credit_note_id = None

        # Receivable first: on a credit sale the returned value first cancels
        # what the customer still OWES on this invoice (AR + credit limit is
        # released); only the remainder (money the customer really paid) is
        # refunded through the chosen method / issued as a credit note.
        refund_dec = Decimal(str(sale_return.total_refund or 0))
        is_credit_invoice = (
            (invoice.payment_method or '').lower() == 'credit'
            or Decimal(str(invoice.credit_amount or 0)) > 0
        )
        balance_before = Decimal(str(invoice.balance_due or 0))
        ar_applied = min(refund_dec, max(balance_before, Decimal("0"))) if is_credit_invoice else Decimal("0")
        paid_out = refund_dec - ar_applied  # value that goes back to the customer

        if sale_return.payment_method == 'credit_note':
            if paid_out > 0:
                # Issue the customer's credit note. The note is ISSUED here; it
                # is never counted as redeemed on the invoice
                # (invoice.credit_note_amount = notes redeemed ON this invoice).
                from app.modules.customers.models import CustomerCreditNotes

                credit_note = CustomerCreditNotes(
                    customer_id=invoice.customer_id,
                    date=tz.now(),
                    amount=paid_out,
                    remark=f"Sale Return: {sale_return.sale_return_no}",
                    invoice_no=invoice.invoice_no
                )
                db.add(credit_note)
                db.flush()

                credit_note_id = credit_note.id
                sale_return.credit_note_id = credit_note_id
                refund_reference = f"CN-{credit_note.id}"
            else:
                refund_reference = f"AR-{sale_return.sale_return_no}"

        elif sale_return.payment_method == 'cash':
            # Cash refund - record as processed
            refund_reference = f"CASH-{sale_return.sale_return_no}"
            
        elif sale_return.payment_method == 'bank_transfer':
            # Bank transfer refund - would need bank details
            refund_reference = f"BT-{sale_return.sale_return_no}"
            
        elif sale_return.payment_method == 'cheque':
            # Cheque refund
            refund_reference = f"CHQ-{sale_return.sale_return_no}"
        
        # Update sale return status
        sale_return.status = 'processed'
        sale_return.refund_status = 'processed'
        sale_return.refund_amount = sale_return.total_refund
        sale_return.refund_date = tz.today()
        sale_return.refund_reference = refund_reference
        sale_return.processed_by = user_id
        
        # Update invoice totals based on refund method
        # Convention (settled-order view after a return):
        #   * credit part: credit_amount and balance_due drop by the receivable
        #     the return cancelled (customer outstanding / credit limit follow);
        #   * cash/bank/cheque refund: paid_amount = money kept (drops by what
        #     was handed back); a credit-note refund leaves paid_amount alone -
        #     the money stays with us as a credit note liability;
        #   * balance_due is NEVER raised by a return - the customer does not
        #     owe the refunded amount;
        #   * invoice.credit_note_amount (notes redeemed ON the invoice) is untouched.
        if is_credit_invoice and ar_applied > 0:
            invoice.credit_amount = max(Decimal("0"), Decimal(str(invoice.credit_amount or 0)) - ar_applied)
            invoice.balance_due = max(Decimal("0"), balance_before - ar_applied)
        if sale_return.payment_method != 'credit_note' and paid_out > 0:
            invoice.paid_amount = max(Decimal("0"), Decimal(str(invoice.paid_amount or 0)) - paid_out)

        # Recalculate payment status. Flush so this return counts as processed.
        db.flush()
        sold_units = int(
            db.query(func.coalesce(func.sum(InvoiceItems.quantity), 0))
            .filter(InvoiceItems.invoice_id == invoice.id).scalar() or 0
        )
        returned_units = int(
            db.query(func.coalesce(func.sum(SaleReturnItems.quantity), 0))
            .join(SaleReturn, SaleReturn.id == SaleReturnItems.sale_return_id)
            .filter(SaleReturn.invoice_id == invoice.id, SaleReturn.status == 'processed')
            .scalar() or 0
        )
        paid_now = Decimal(str(invoice.paid_amount or 0))
        balance_now = Decimal(str(invoice.balance_due or 0))
        if sold_units > 0 and returned_units >= sold_units and balance_now <= 0:
            invoice.payment_status = PaymentStatus.REFUNDED
        elif balance_now <= 0:
            invoice.payment_status = PaymentStatus.PAID
        elif paid_now > 0:
            invoice.payment_status = PaymentStatus.PARTIAL
        else:
            invoice.payment_status = PaymentStatus.UNPAID
        if is_credit_invoice and balance_now <= 0 and invoice.approval_status == DocumentStatus.APPROVED:
            invoice.approval_status = DocumentStatus.COMPLETED

        # Scenario 30: Auto-post sale return reversal to GL
        try:
            from app.modules.sales.accounting_integration import SalesAccountingIntegration
            gl_integration = SalesAccountingIntegration(db)
            gl_integration.post_sale_return_to_gl(sale_return, user_id, ar_applied=ar_applied)
        except Exception as e:
            import logging
            logging.getLogger(__name__).error(
                f"GL posting failed for sale return {sale_return.sale_return_no}: {e}"
            )
            record_gl_commit_failure(
                db,
                reference_type="SaleReturn",
                reference_id=sale_return.id,
                reference_no=sale_return.sale_return_no,
                branch_code=sale_return.branch_code,
                transaction_type="Sale",
                description=f"Sale return GL posting failed ({sale_return.sale_return_no})",
                error=e,
                user_id=user_id,
            )

        log_audit(
            db,
            user_id=user_id or 0,
            action="process",
            entity_type="sale_return",
            entity_id=sale_return.id,
            changes={"status": str(sale_return.status)},
        )

        db.commit()
        
        # Update customer credit balance if this return affects a credit invoice
        # (balance_due may have been reduced by credit note, changing outstanding credit)
        if invoice.customer_id and is_credit_invoice:
            try:
                customer_credit_service.update_customer_credit_balance(db, invoice.customer_id)
            except Exception as cred_err:
                import logging
                logging.getLogger(__name__).warning(
                    f"Customer credit balance update after sale return {sale_return.sale_return_no} "
                    f"failed (non-blocking): {cred_err}"
                )
        
        db.refresh(sale_return)
        
        return {
            "sale_return": sale_return,
            "credit_note_id": credit_note_id,
            "refund_reference": refund_reference,
            "items_restocked": items_restocked,
            "items_to_company_assets": items_to_company_assets,
            "message": f"Sale return processed successfully. {items_restocked} items restocked. {items_to_company_assets} items saved to company assets."
        }
    
    def delete_sale_return(self, db: Session, return_id: int, user_id: Optional[int] = None):
        """Delete a pending sale return."""
        sale_return = self.get_sale_return(db, return_id)

        if sale_return.status not in [DocumentStatus.PENDING, DocumentStatus.REJECTED]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot delete a processed or approved sale return"
            )

        return_id_for_log = sale_return.id
        return_no_for_log = sale_return.sale_return_no
        db.delete(sale_return)

        log_audit(
            db,
            user_id=user_id or 0,
            action="delete",
            entity_type="sale_return",
            entity_id=return_id_for_log,
            changes={"return_no": return_no_for_log},
        )

        db.commit()
        return {"message": "Sale return deleted successfully"}
    
    def get_return_statistics(self, db: Session, branch_codes: Optional[List[str]] = None):
        """Get sale return statistics for dashboard. ``branch_codes`` limits it to those branches (None = all)."""
        today = tz.today()
        current_month_start = today.replace(day=1)
        scope = [SaleReturn.branch_code.in_(branch_codes)] if branch_codes is not None else []
        
        total_returns = db.query(func.count(SaleReturn.id)).filter(*scope).scalar() or 0
        pending_returns = db.query(func.count(SaleReturn.id)).filter(
            SaleReturn.status == DocumentStatus.PENDING, *scope
        ).scalar() or 0
        
        current_month_returns = db.query(func.count(SaleReturn.id)).filter(
            SaleReturn.added_date >= current_month_start, *scope
        ).scalar() or 0
        
        total_refunded = db.query(func.coalesce(func.sum(SaleReturn.refund_amount), 0)).filter(
            SaleReturn.refund_status == 'processed', *scope
        ).scalar() or 0
        
        return {
            "total_returns": total_returns,
            "pending_returns": pending_returns,
            "current_month_returns": current_month_returns,
            "total_refunded": float(total_refunded)
        }
    
    def check_credit_settlement(self, db: Session, invoice, payment_data: schemas.CreditPaymentCreate, user_id: int,
                                amount: Optional[float] = None, require_cheque_bank: bool = True) -> None:
        """Every rule a credit settlement must pass, without writing anything. ``amount`` is the total being settled
        on this invoice (a multi-line settlement checks the sum of its lines before applying the first - SAL-06)."""
        from app.modules.customers.models import CustomerCreditsSettleTransaction

        # SAL-18: a cheque settlement is only traceable (and depositable) with its number and bank
        # (the customer-settlement API has no bank field, so only the number is required there)
        if (payment_data.payment_method or "").lower() == "cheque" and not (
            payment_data.cheque_number and (payment_data.cheque_bank or not require_cheque_bank)
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A cheque payment needs the cheque number and the bank." if require_cheque_bank else "A cheque payment needs the cheque number.",
            )

        # Branch isolation: only settle payments for invoices in the user's branch(es).
        self._assert_branch_access(db, user_id, invoice.branch_code)
        
        # Validate it's a credit invoice
        if (invoice.payment_method or '').lower() != 'credit' and (invoice.credit_amount or 0) <= 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This invoice is not a credit sale"
            )
        
        # Validate invoice is approved/completed
        if invoice.approval_status not in ['approved', 'completed']:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot settle payment for invoice with status: {invoice.approval_status}"
            )
        
        # M5: a settlement is dated between the order date and today; the transaction and its journal entry use that date
        _today = tz.today()
        _order_day = invoice.created_date.date() if isinstance(invoice.created_date, datetime) else invoice.created_date
        if payment_data.payment_date > _today:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"The payment date ({payment_data.payment_date}) cannot be in the future.",
            )
        if _order_day and payment_data.payment_date < _order_day:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"The payment date ({payment_data.payment_date}) cannot be before the order date ({_order_day}).",
            )

        # Validate payment amount (accounting for pending bank transfer amounts)
        pending_bt_amount = db.query(func.coalesce(func.sum(CustomerCreditsSettleTransaction.payment_amount), 0)).filter(
            CustomerCreditsSettleTransaction.invoice_id == invoice.id,
            CustomerCreditsSettleTransaction.status == "pending_verification"
        ).scalar() or 0
        effective_balance = float(Decimal(str(invoice.balance_due)) - Decimal(str(pending_bt_amount)))
        requested = payment_data.payment_amount if amount is None else amount
        if requested > effective_balance + 1e-9:
            detail_msg = f"Payment amount (Rs. {requested:,.2f}) exceeds available balance (Rs. {effective_balance:,.2f})"
            if float(pending_bt_amount) > 0:
                detail_msg += f". Note: Rs. {float(pending_bt_amount):,.2f} is pending bank transfer verification."
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=detail_msg
            )

    @staticmethod
    def _refuse_repeated_settlement(db: Session, payments: List[schemas.CreditPaymentCreate]) -> None:
        """A double click on a part payment would take the same amount off the invoice twice."""
        from app.modules.customers.models import CustomerCreditsSettleTransaction
        from app.modules.finance.guards import refuse_repeat

        for p in payments:
            refuse_repeat(db, CustomerCreditsSettleTransaction, "payment", {
                "invoice_id": p.invoice_id, "payment_method": p.payment_method, "payment_amount": Decimal(str(p.payment_amount)),
                "payment_method_number": p.cheque_number or p.card_ref_number or p.bank_transfer_ref,
            }, CustomerCreditsSettleTransaction.status != "rejected")

    def settle_credit_payment(self, db: Session, payment_data: schemas.CreditPaymentCreate, user_id: int,
                              require_cheque_bank: bool = True):
        """
        Settle (full or partial) payment for a credit sales order.
        Creates settlement record and updates invoice payment status.
        Standard ERP credit payment settlement flow.
        """
        self._refuse_repeated_settlement(db, [payment_data])
        applied = self._apply_credit_payment(db, payment_data, user_id, require_cheque_bank=require_cheque_bank)
        db.commit()
        self._after_credit_payments_commit(db, [applied], user_id)
        return applied["result"]

    def settle_credit_payments(self, db: Session, payments: List[schemas.CreditPaymentCreate], user_id: int):
        """Settle several payment rows (any mix of invoices and methods) as one transaction: if any row is
        refused, nothing is posted. Rows on the same invoice are checked against the balance left by the rows
        before them."""
        self._refuse_repeated_settlement(db, payments)
        savepoint = db.begin_nested()
        try:
            applied = [self._apply_credit_payment(db, p, user_id) for p in payments]
        except Exception:
            savepoint.rollback()
            raise
        savepoint.commit()
        db.commit()
        self._after_credit_payments_commit(db, applied, user_id)
        return [a["result"] for a in applied]

    def _after_credit_payments_commit(self, db: Session, applied: List[dict], user_id: int) -> None:
        """Customer credit refresh and GL posting for settlements that changed an invoice balance (a bank
        transfer waits for verification)."""
        posted = [a for a in applied if not a["pending"]]
        for customer_id in dict.fromkeys(a["customer_id"] for a in posted):
            customer_credit_service.update_customer_credit_balance(db, customer_id)

        # Post credit settlement to GL (Dr Cash/Bank/Card, Cr Trade Debtors)
        for a in posted:
            try:
                from app.modules.finance.purchase_expense_payroll_gl import PurchaseExpensePayrollGL
                gl_service = PurchaseExpensePayrollGL(db)
                gl_service.post_customer_credit_settlement_to_gl(
                    a["credit_settle"], [a["settle_transaction"]], user_id=user_id
                )
                db.commit()
            except Exception as gl_err:
                import logging
                logging.getLogger(__name__).warning(
                    f"GL posting for credit settlement {a['credit_settle'].customer_credits_settle_no} failed (non-blocking): {gl_err}"
                )

    def _apply_credit_payment(self, db: Session, payment_data: schemas.CreditPaymentCreate, user_id: int,
                              require_cheque_bank: bool = True) -> dict:
        """Validate and write one settlement row (flushed, not committed)."""
        from app.modules.customers.models import CustomerCreditsSettle, CustomerCreditsSettleTransaction
        from app.modules.finance.models import ChequePayments, CardPayments, BankDeposits
        
        # Lock the invoice row to prevent concurrent payment updates
        invoice = db.query(Invoice).filter(Invoice.id == payment_data.invoice_id).with_for_update().first()
        if not invoice:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Invoice with id {payment_data.invoice_id} not found"
            )
        
        self.check_credit_settlement(db, invoice, payment_data, user_id, require_cheque_bank=require_cheque_bank)

        # Generate settlement number with advisory lock for concurrency safety
        year = tz.year()
        settle_prefix = f"CCS-{year}"
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:prefix))"), {"prefix": settle_prefix})
        last_settle = (
            db.query(CustomerCreditsSettle)
            .filter(CustomerCreditsSettle.customer_credits_settle_no.like(f"{settle_prefix}-%"))
            .order_by(CustomerCreditsSettle.id.desc())
            .first()
        )
        if last_settle:
            try:
                last_seq = int(last_settle.customer_credits_settle_no.split("-")[-1])
                next_seq = last_seq + 1
            except (ValueError, IndexError):
                next_seq = 1
        else:
            next_seq = 1
        settle_no = f"{settle_prefix}-{next_seq:05d}"
        
        # Create credit settle record
        # the settlement (and the journal entry dated from it) carries the validated payment date
        _now = tz.now()
        credit_settle = CustomerCreditsSettle(
            customer_credits_settle_no=settle_no,
            branch_code=invoice.branch_code,
            created_date=datetime.combine(payment_data.payment_date, _now.time()),
            customer_id=invoice.customer_id
        )
        db.add(credit_settle)
        db.flush()
        
        # Create payment record based on method
        payment_method = payment_data.payment_method.lower()
        bank_deposit = None  # Will be set if payment_method is bank_transfer
        
        # Handle cheque payment
        if payment_method == "cheque":
            cheque_payment = ChequePayments(
                cheque_number=str(payment_data.cheque_number).strip() if payment_data.cheque_number else "",
                branch_code=invoice.branch_code,
                from_party=(invoice.customer.customer_name or "Customer")[:50],
                bank=payment_data.cheque_bank or "",
                amount=payment_data.payment_amount,
                cheque_date=payment_data.cheque_date or payment_data.payment_date,
                deposit_date=payment_data.payment_date,
                remark=payment_data.remarks or f"Credit settlement for {invoice.invoice_no}",
                payment_for="Credit Settlement",
                invoice_no=invoice.invoice_no,
                # booked straight to the bank by the settlement journal entry
                status="deposited",
                status_date=payment_data.payment_date,
            )
            db.add(cheque_payment)
            db.flush()
        
        # Handle card payment
        elif payment_method in ["card_visa", "card_mastercard", "card_amex"]:
            card_type_map = {
                "card_visa": "VISA",
                "card_mastercard": "MASTER",
                "card_amex": "AMEX"
            }
            remark_parts = []
            if payment_data.card_holder_name:
                remark_parts.append(payment_data.card_holder_name)
            if payment_data.service_charge_amount and payment_data.service_charge_amount > 0:
                remark_parts.append(f"Service Charge: Rs. {payment_data.service_charge_amount:,.2f}")
            card_payment = CardPayments(
                card_type=card_type_map.get(payment_method, "VISA"),
                amount=payment_data.payment_amount + (payment_data.service_charge_amount or 0),
                date_time=tz.now(),
                remark=" | ".join(remark_parts) if remark_parts else f"Credit settlement for {invoice.invoice_no}",
                ref_number=payment_data.card_ref_number or "",
                invoice_no=invoice.invoice_no,
                deposited=True
            )
            db.add(card_payment)
            db.flush()
        
        # Handle bank transfer
        elif payment_method == "bank_transfer":
            bank_deposit = BankDeposits(
                deposits_amount=payment_data.payment_amount,
                remarks=f"Ref: {payment_data.bank_transfer_ref}" if payment_data.bank_transfer_ref else f"Credit settlement for {invoice.invoice_no}",
                created_date=tz.now(),
                branch_code=invoice.branch_code,
                bank_name=payment_data.bank_name or "",
                user_id=user_id,
                payment_for="Credit Settlement",
                invoice_no=invoice.invoice_no,
                verified=False,
                returned=False
            )
            db.add(bank_deposit)
            db.flush()
        
        # Create settlement transaction
        txn_remarks = payment_data.remarks
        if payment_data.service_charge_amount and payment_data.service_charge_amount > 0:
            sc_text = f"Service Charge: Rs. {payment_data.service_charge_amount:,.2f}"
            if txn_remarks:
                txn_remarks = f"{txn_remarks} ({sc_text})"
            else:
                txn_remarks = sc_text

        # Determine bank_deposit_id if bank transfer
        linked_bank_deposit_id = None
        if payment_method == "bank_transfer" and bank_deposit:
            linked_bank_deposit_id = bank_deposit.id

        settle_transaction = CustomerCreditsSettleTransaction(
            payment_method=payment_data.payment_method,
            cheque_date=payment_data.cheque_date or payment_data.payment_date,
            payment_amount=payment_data.payment_amount,
            payment_method_number=payment_data.cheque_number or payment_data.card_ref_number or payment_data.bank_transfer_ref,
            remarks=txn_remarks,
            created_date=payment_data.payment_date,
            customer_credit_settle_id=credit_settle.id,
            invoice_id=invoice.id,
            status="pending_verification" if payment_method == "bank_transfer" else "completed",
            bank_deposit_id=linked_bank_deposit_id
        )
        settle_transaction.service_charge_amount = Decimal(str(payment_data.service_charge_amount or 0))
        db.add(settle_transaction)
        if payment_method == "cheque":
            db.flush()
            cheque_payment.settlement_transaction_id = settle_transaction.id
        
        # For bank transfers: defer balance update and GL posting until verification
        if payment_method == "bank_transfer":
            db.flush()
            return {
                "pending": True,
                "customer_id": invoice.customer_id,
                "credit_settle": credit_settle,
                "settle_transaction": settle_transaction,
                "result": {
                    "invoice_id": invoice.id,
                    "payment_amount": payment_data.payment_amount,
                    "previous_balance": invoice.balance_due,
                    "new_balance": invoice.balance_due,  # Unchanged — pending verification
                    "payment_status": "pending_bank_verification",
                    "settlement_record_id": credit_settle.id,
                    "message": f"Bank transfer payment of Rs. {payment_data.payment_amount:,.2f} submitted for verification. Balance will be updated after verification."
                },
            }
        
        # Update invoice payment tracking (non-bank-transfer methods)
        previous_balance = invoice.balance_due
        invoice.paid_amount = float(Decimal(str(invoice.paid_amount)) + Decimal(str(payment_data.payment_amount)))
        invoice.balance_due = float(Decimal(str(invoice.balance_due)) - Decimal(str(payment_data.payment_amount)))
        
        # Update payment status
        if invoice.balance_due <= 0:
            invoice.payment_status = PaymentStatus.PAID
            invoice.balance_due = 0  # Ensure no negative balance
            invoice.approval_status = DocumentStatus.COMPLETED
        elif invoice.paid_amount > 0:
            invoice.payment_status = PaymentStatus.PARTIAL
        
        db.flush()
        
        return {
            "pending": False,
            "customer_id": invoice.customer_id,
            "credit_settle": credit_settle,
            "settle_transaction": settle_transaction,
            "result": {
                "invoice_id": invoice.id,
                "payment_amount": payment_data.payment_amount,
                "previous_balance": previous_balance,
                "new_balance": invoice.balance_due,
                "payment_status": invoice.payment_status,
                "settlement_record_id": credit_settle.id,
                "message": f"Payment of Rs. {payment_data.payment_amount:,.2f} recorded successfully. New balance: Rs. {invoice.balance_due:,.2f}"
            },
        }
    
    def get_invoice_payment_history(self, db: Session, invoice_id: int):
        """Get payment history for a credit invoice."""
        from app.modules.customers.models import CustomerCreditsSettleTransaction
        
        invoice = self.get_invoice(db, invoice_id)
        
        if (invoice.payment_method or '').lower() != 'credit' and (invoice.credit_amount or 0) <= 0:
            return []
        
        transactions = db.query(CustomerCreditsSettleTransaction).filter(
            CustomerCreditsSettleTransaction.invoice_id == invoice_id
        ).order_by(CustomerCreditsSettleTransaction.created_date.desc()).all()
        
        # Calculate running balance
        current_balance = invoice.credit_amount
        history = []
        
        # Sort by date ascending for balance calculation
        sorted_transactions = sorted(transactions, key=lambda x: x.created_date)
        
        pm_map = {
            "cash": "Cash",
            "card": "Card",
            "card_visa": "Visa Card",
            "card_mastercard": "Mastercard",
            "card_amex": "Amex Card",
            "bank_transfer": "Bank Transfer",
            "bank": "Bank Transfer",
            "cheque": "Cheque",
        }
        
        for trans in sorted_transactions:
            # Only deduct from balance for completed transactions
            if not hasattr(trans, 'status') or trans.status == "completed":
                current_balance -= trans.payment_amount
            
            # Add status indicator for pending/rejected bank transfers
            payment_method_display = pm_map.get(trans.payment_method.lower(), trans.payment_method) if trans.payment_method else ""
            txn_status = getattr(trans, 'status', 'completed')
            if txn_status == "pending_verification":
                payment_method_display += " (Pending Verification)"
            elif txn_status == "rejected":
                payment_method_display += " (Rejected)"
            
            history.append({
                "id": trans.id,
                "payment_date": trans.created_date,
                "payment_method": payment_method_display,
                "payment_amount": float(trans.payment_amount),
                "balance_after_payment": float(current_balance),
                "remarks": trans.remarks,
                "created_at": trans.credit_settle.created_date
            })
        
        # Return in descending order (most recent first)
        return list(reversed(history))

    def get_pending_bank_transfers(
        self, 
        db: Session, 
        branch_code: Optional[str] = None,
        user_branches: Optional[List[str]] = None
    ):
        """Get all invoices with bank transfer payments (all statuses)."""
        from app.auth.models import User
        
        query = db.query(Invoice).filter(
            Invoice.payment_method == "bank_transfer"
        )
        
        # Apply branch filter
        if user_branches:
            query = query.filter(Invoice.branch_code.in_(user_branches))
        elif branch_code:
            query = query.filter(Invoice.branch_code == branch_code)
        
        invoices = query.order_by(Invoice.created_date.desc(), Invoice.id.desc()).all()
        
        result = []
        for inv in invoices:
            # Get customer name
            customer_name = inv.customer.customer_name if inv.customer else "Unknown"
            
            # Get created by user name
            created_by_name = None
            if inv.sale_rep_id:
                user = db.query(User).filter(User.id == inv.sale_rep_id).first()
                if user:
                    created_by_name = f"{user.first_name} {user.last_name}".strip() or user.username
            
            # Get items
            items = []
            for item in inv.items:
                items.append({
                    "id": item.id,
                    "product_id": item.product_id,
                    "quantity": item.quantity,
                    "selling_price": float(item.selling_price),
                    "minimum_selling_price": float(item.minimum_selling_price),
                    "warrenty_month": item.warrenty_month,
                    "barcode": item.barcode,
                    "discount_percent": float(item.discount_percent or 0),
                    "discount_amount": float(item.discount_amount or 0),
                    "line_total": float(item.line_total or 0),
                    "invoice_id": item.invoice_id,
                    "created_date": item.created_date
                })
            
            # Get verified by user name
            verified_by_name = None
            if inv.bank_transfer_verified_by:
                verified_user = db.query(User).filter(User.id == inv.bank_transfer_verified_by).first()
                if verified_user:
                    verified_by_name = f"{verified_user.first_name} {verified_user.last_name}".strip() or verified_user.username
            
            result.append({
                "id": inv.id,
                "invoice_no": inv.invoice_no,
                "customer_id": inv.customer_id,
                "customer_name": customer_name,
                "branch_code": inv.branch_code,
                "bank_transfer_amount": float(inv.bank_transfer_amount),
                "bank_transfer_ref": inv.bank_transfer.remarks if inv.bank_transfer else None,
                "bank_name": inv.bank_transfer.bank_name if inv.bank_transfer else None,
                "grand_total": float(inv.grand_total),
                "created_date": inv.created_date_time,
                "created_by_name": created_by_name,
                "bank_transfer_status": inv.bank_transfer_status,
                "bank_transfer_verified_by_name": verified_by_name,
                "bank_transfer_verified_at": inv.bank_transfer_verified_date,
                "bank_transfer_rejection_reason": inv.bank_transfer_rejection_reason,
                "items": items,
                "source": "sales_order",
                "settlement_transaction_id": None
            })
        
        # --- Also include credit settlement bank transfers ---
        from app.modules.customers.models import CustomerCreditsSettleTransaction
        from app.modules.finance.models import BankDeposits as BankDepositsModel

        cs_query = db.query(CustomerCreditsSettleTransaction).filter(
            CustomerCreditsSettleTransaction.payment_method.ilike("%bank%"),
            CustomerCreditsSettleTransaction.status.in_(["pending_verification", "completed", "rejected"])
        )

        cs_txns = cs_query.order_by(CustomerCreditsSettleTransaction.created_date.desc()).all()

        for txn in cs_txns:
            cs_invoice = txn.invoice
            if not cs_invoice:
                continue

            # Apply branch filter
            if user_branches and cs_invoice.branch_code not in user_branches:
                continue
            elif branch_code and cs_invoice.branch_code != branch_code:
                continue

            customer_name = cs_invoice.customer.customer_name if cs_invoice.customer else "Unknown"

            # Get bank deposit details
            bt_ref = None
            bt_bank = None
            if txn.bank_deposit_id:
                bd = db.query(BankDepositsModel).filter(BankDepositsModel.id == txn.bank_deposit_id).first()
                if bd:
                    bt_ref = bd.remarks
                    bt_bank = bd.bank_name

            # Map status
            status_map = {
                "pending_verification": "pending_verification",
                "completed": "verified",
                "rejected": "rejected"
            }

            # Get created by user name
            created_by_name = None
            if cs_invoice.sale_rep_id:
                user = db.query(User).filter(User.id == cs_invoice.sale_rep_id).first()
                if user:
                    created_by_name = f"{user.first_name} {user.last_name}".strip() or user.username

            result.append({
                "id": cs_invoice.id,
                "invoice_no": cs_invoice.invoice_no,
                "customer_id": cs_invoice.customer_id,
                "customer_name": customer_name,
                "branch_code": cs_invoice.branch_code,
                "bank_transfer_amount": float(txn.payment_amount),
                "bank_transfer_ref": bt_ref,
                "bank_name": bt_bank,
                "grand_total": float(cs_invoice.grand_total),
                "created_date": txn.credit_settle.created_date if txn.credit_settle else txn.created_date,
                "created_by_name": created_by_name,
                "bank_transfer_status": status_map.get(txn.status, txn.status),
                "bank_transfer_verified_by_name": None,
                "bank_transfer_verified_at": None,
                "bank_transfer_rejection_reason": txn.remarks if txn.status == "rejected" else None,
                "items": [],
                "source": "credit_settlement",
                "settlement_transaction_id": txn.id
            })

        return result

    def confirm_bank_transfer(
        self, 
        db: Session, 
        invoice_id: int, 
        action: str, 
        user_id: int,
        rejection_reason: Optional[str] = None
    ):
        """Confirm (verify) or reject a bank transfer payment."""
        # Lock the invoice row to prevent concurrent verify/reject
        invoice = db.query(Invoice).filter(Invoice.id == invoice_id).with_for_update().first()
        if invoice:
            set_stock_reference(db, "sales_order", invoice.id, invoice.invoice_no)
        
        if not invoice:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Invoice not found"
            )
        
        if invoice.payment_method != "bank_transfer":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invoice is not a bank transfer payment"
            )
        
        if invoice.bank_transfer_status != "pending_verification":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Bank transfer is not pending verification. Current status: {invoice.bank_transfer_status}"
            )
        
        def _val(v):
            return getattr(v, "value", v)

        is_cancelled = (
            invoice.status is False
            or _val(invoice.payment_status) == PaymentStatus.CANCELLED.value
            or _val(invoice.approval_status) == DocumentStatus.CANCELLED.value
        )
        if action == "verify" and is_cancelled:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Order {invoice.invoice_no} is cancelled; reject this transfer instead of verifying it.",
            )

        if action == "verify":
            # SAL-03: an order whose transfer does not cover it (created before the create-time check) is not paid
            _tendered = sum(
                (Decimal(str(v or 0)) for v in (
                    invoice.cash_amount, invoice.card_visa_amount, invoice.card_mastercard_amount,
                    invoice.card_amex_amount, invoice.cheque_amount, invoice.bank_transfer_amount,
                )),
                Decimal("0"),
            )
            if abs(_tendered - Decimal(str(invoice.grand_total or 0))) > PAYMENT_EPSILON:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"The recorded payments ({float(_tendered):.2f}) do not match the order total "
                        f"({float(invoice.grand_total or 0):.2f}). Reject this transfer and record the order again."
                    ),
                )
            # Mark as verified and complete the sale
            invoice.bank_transfer_status = "verified"
            invoice.bank_transfer_verified_by = user_id
            invoice.bank_transfer_verified_date = tz.now()
            invoice.approval = True
            invoice.approval_status = DocumentStatus.COMPLETED
            invoice.paid_amount = float(invoice.grand_total)
            invoice.balance_due = 0
            invoice.payment_status = PaymentStatus.PAID
            
            # Mark bank deposit as verified
            if invoice.bank_transfer:
                invoice.bank_transfer.verified = True
                invoice.bank_transfer.status = "confirmed"
                invoice.bank_transfer.confirmed_by = user_id
                invoice.bank_transfer.confirmed_date = tz.now()
            
            # Mark reserved stock as sold (lock rows to prevent concurrent modification)
            for item in invoice.items:
                if item.sales_stock_id:
                    stock_item = db.query(SalesStock).filter(
                        SalesStock.id == item.sales_stock_id
                    ).with_for_update().first()
                    if stock_item and stock_item.status == StockStatus.RESERVED:
                        stock_item.status = StockStatus.SOLD
                        stock_item.is_active = False
            
            # Scenario 30: Auto-post to GL on bank transfer verification
            try:
                from app.modules.sales.accounting_integration import SalesAccountingIntegration
                gl_integration = SalesAccountingIntegration(db)
                gl_integration.post_all_for_invoice(invoice, user_id)
            except Exception as e:
                import logging
                logging.getLogger(__name__).error(
                    f"GL posting failed for verified bank transfer {invoice.invoice_no}: {e}"
                )
                record_gl_commit_failure(
                    db,
                    reference_type="Invoice",
                    reference_id=invoice.id,
                    reference_no=invoice.invoice_no,
                    branch_code=invoice.branch_code,
                    transaction_type="Sale",
                    description=f"Sale GL posting failed on bank-transfer verify ({invoice.invoice_no})",
                    error=e,
                    user_id=user_id,
                )
            
            db.commit()
            db.refresh(invoice)
            
            return {
                "success": True,
                "message": f"Bank transfer verified. Sales order {invoice.invoice_no} is now complete.",
                "invoice_no": invoice.invoice_no,
                "status": "completed"
            }
        
        elif action == "reject":
            if not rejection_reason:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Rejection reason is required"
                )
            
            # Mark as rejected and cancel the order
            invoice.bank_transfer_status = "rejected"
            invoice.bank_transfer_verified_by = user_id
            invoice.bank_transfer_verified_date = tz.now()
            invoice.bank_transfer_rejection_reason = rejection_reason
            invoice.approval = False
            invoice.approval_status = DocumentStatus.CANCELLED
            invoice.payment_status = PaymentStatus.CANCELLED  # M4: a cancelled order owes nothing
            invoice.balance_due = 0
            invoice.credit_amount = 0
            invoice.status = False

            # H10: void the order's pending deposit; give back vouchers / coupon / advance it consumed
            self._void_pending_bank_deposits(db, invoice, user_id)
            self._release_invoice_instruments(db, invoice, user_id=user_id)

            # Release reserved stock back to available (lock rows to prevent concurrent modification)
            for item in invoice.items:
                if item.sales_stock_id:
                    stock_item = db.query(SalesStock).filter(
                        SalesStock.id == item.sales_stock_id
                    ).with_for_update().first()
                    if stock_item and stock_item.status == StockStatus.RESERVED:
                        stock_item.status = StockStatus.AVAILABLE
                        stock_item.is_active = True
            
            db.commit()
            db.refresh(invoice)
            
            return {
                "success": True,
                "message": f"Bank transfer rejected. Sales order {invoice.invoice_no} has been cancelled.",
                "invoice_no": invoice.invoice_no,
                "status": "cancelled"
            }
        
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid action. Use 'verify' or 'reject'."
            )

    def confirm_credit_settlement_bank_transfer(
        self,
        db: Session,
        transaction_id: int,
        action: str,
        user_id: int,
        rejection_reason: Optional[str] = None
    ):
        """
        Verify or reject a credit settlement bank transfer payment.
        Mirrors the sales order bank transfer verification flow.
        - verify: Apply the deferred balance update, mark BankDeposit verified, post GL
        - reject: Void the settlement transaction, mark BankDeposit rejected
        """
        from app.modules.customers.models import CustomerCreditsSettle, CustomerCreditsSettleTransaction
        from app.modules.finance.models import BankDeposits

        # Lock the transaction row
        txn = db.query(CustomerCreditsSettleTransaction).filter(
            CustomerCreditsSettleTransaction.id == transaction_id
        ).with_for_update().first()

        if not txn:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Settlement transaction not found"
            )

        if txn.status != "pending_verification":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Transaction is not pending verification. Current status: {txn.status}"
            )

        # Lock the related invoice
        invoice = db.query(Invoice).filter(
            Invoice.id == txn.invoice_id
        ).with_for_update().first()

        if not invoice:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Related invoice not found"
            )

        credit_settle = db.query(CustomerCreditsSettle).filter(
            CustomerCreditsSettle.id == txn.customer_credit_settle_id
        ).first()

        if action == "verify":
            # Mark transaction as completed
            txn.status = "completed"

            # Apply the deferred balance update
            invoice.paid_amount = float(Decimal(str(invoice.paid_amount)) + Decimal(str(txn.payment_amount)))
            invoice.balance_due = float(Decimal(str(invoice.balance_due)) - Decimal(str(txn.payment_amount)))

            # Update payment status
            if invoice.balance_due <= 0:
                invoice.payment_status = PaymentStatus.PAID
                invoice.balance_due = 0
                invoice.approval_status = DocumentStatus.COMPLETED
            elif invoice.paid_amount > 0:
                invoice.payment_status = PaymentStatus.PARTIAL

            # Mark linked BankDeposit as verified
            if txn.bank_deposit_id:
                bank_deposit = db.query(BankDeposits).filter(
                    BankDeposits.id == txn.bank_deposit_id
                ).first()
                if bank_deposit:
                    bank_deposit.verified = True
                    bank_deposit.confirmed_by = user_id
                    bank_deposit.confirmed_date = tz.now()
                    bank_deposit.status = "confirmed"

            db.commit()

            # Update customer credit balance
            customer_credit_service.update_customer_credit_balance(db, invoice.customer_id)

            # Post credit settlement to GL
            try:
                from app.modules.finance.purchase_expense_payroll_gl import PurchaseExpensePayrollGL
                gl_service = PurchaseExpensePayrollGL(db)
                gl_service.post_customer_credit_settlement_to_gl(
                    credit_settle, [txn], user_id=user_id
                )
                db.commit()
            except Exception as gl_err:
                import logging
                logging.getLogger(__name__).warning(
                    f"GL posting for verified credit settlement bank transfer "
                    f"{credit_settle.customer_credits_settle_no} failed (non-blocking): {gl_err}"
                )

            db.refresh(invoice)

            return {
                "success": True,
                "message": f"Bank transfer verified. Payment of Rs. {float(txn.payment_amount):,.2f} applied to invoice {invoice.invoice_no}.",
                "invoice_no": invoice.invoice_no,
                "status": "completed"
            }

        elif action == "reject":
            if not rejection_reason:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Rejection reason is required"
                )

            # Mark transaction as rejected
            txn.status = "rejected"
            txn.remarks = f"{txn.remarks or ''} | REJECTED: {rejection_reason}".strip(" |")

            # Mark linked BankDeposit as rejected
            if txn.bank_deposit_id:
                bank_deposit = db.query(BankDeposits).filter(
                    BankDeposits.id == txn.bank_deposit_id
                ).first()
                if bank_deposit:
                    bank_deposit.returned = True
                    bank_deposit.status = "rejected"
                    bank_deposit.confirmed_by = user_id
                    bank_deposit.confirmed_date = tz.now()

            db.commit()

            # a rejected settlement never reduced balance_due; recompute so left_credit_amount stays consistent
            customer_credit_service.update_customer_credit_balance(db, invoice.customer_id)

            return {
                "success": True,
                "message": f"Bank transfer rejected for invoice {invoice.invoice_no}. Reason: {rejection_reason}",
                "invoice_no": invoice.invoice_no,
                "status": "rejected"
            }

        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid action. Use 'verify' or 'reject'."
            )


class PaymentCardService:
    """Service for managing payment card configurations."""
    
    def get_all(self, db: Session, active_only: bool = False):
        """Get all payment cards, optionally filtered by active status."""
        from app.modules.sales.models import PaymentCard
        
        query = db.query(PaymentCard)
        if active_only:
            query = query.filter(PaymentCard.active == True)
        return query.order_by(PaymentCard.card_name).all()
    
    def get_by_id(self, db: Session, card_id: int):
        """Get a specific payment card by ID."""
        from app.modules.sales.models import PaymentCard
        
        card = db.query(PaymentCard).filter(PaymentCard.id == card_id).first()
        if not card:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Payment card not found"
            )
        return card
    
    def create(self, db: Session, card_data: schemas.PaymentCardCreate):
        """Create a new payment card."""
        from app.modules.sales.models import PaymentCard
        
        # Check for duplicate card name (SAL-21: names differing only in case are the same card)
        existing = db.query(PaymentCard).filter(
            func.lower(PaymentCard.card_name) == card_data.card_name.lower()
        ).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Payment card '{card_data.card_name}' already exists"
            )
        
        card = PaymentCard(
            card_name=card_data.card_name,
            card_type=card_data.card_type,
            service_charge_percent=card_data.service_charge_percent,
            description=card_data.description,
            active=card_data.active,
        )
        db.add(card)
        db.commit()
        db.refresh(card)
        return card
    
    def update(self, db: Session, card_id: int, card_data: schemas.PaymentCardUpdate):
        """Update an existing payment card."""
        from app.modules.sales.models import PaymentCard
        
        card = self.get_by_id(db, card_id)
        
        # Check for duplicate card name if name is being changed
        if "card_name" in card_data.model_fields_set and card_data.card_name is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="card_name cannot be empty")
        if card_data.card_name and card_data.card_name != card.card_name:
            existing = db.query(PaymentCard).filter(
                func.lower(PaymentCard.card_name) == card_data.card_name.lower(),
                PaymentCard.id != card_id
            ).first()
            if existing:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Payment card '{card_data.card_name}' already exists"
                )
        
        # Update fields
        update_data = card_data.model_dump(exclude_unset=True)
        for field, value in update_data.items():
            setattr(card, field, value)
        
        db.commit()
        db.refresh(card)
        return card
    
    def delete(self, db: Session, card_id: int):
        """Soft delete a payment card by setting active=False."""
        card = self.get_by_id(db, card_id)
        card.active = False
        db.commit()
    
    def calculate_service_charge(self, db: Session, card_id: int, amount: float) -> dict:
        """Calculate service charge for a card payment."""
        card = self.get_by_id(db, card_id)
        service_charge = amount * (float(card.service_charge_percent) / 100)
        return {
            "amount": amount,
            "service_charge_percent": float(card.service_charge_percent),
            "service_charge": round(service_charge, 2),
            "total_amount": round(amount + service_charge, 2),
        }


sales_service = SalesService()
payment_card_service = PaymentCardService()
