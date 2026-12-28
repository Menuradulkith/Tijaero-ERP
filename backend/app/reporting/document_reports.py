import base64
from datetime import date, datetime
from pathlib import Path
from typing import Literal, Optional
from collections import OrderedDict

import app.models  # Ensures all relationships are resolving correctly
from app.auth.models import Branch
from app.core import timezone as tz
from app.modules.common.models import Locations
from app.modules.customers.commission_models import CustomerAgentCommission
from app.modules.customers.models import Customer, CustomerGiftVoucher, VoucherUsage
from app.modules.employees.models import (
    Employee,
    EmployeePayroll,
    EmployeeSalaryProfile,
)
from app.modules.finance.accounting_models import (
    ChartOfAccounts,
    JournalEntry,
    JournalEntryLine,
)
from app.modules.finance.models import Expenses
from app.modules.inventory.models import SalesStock
from app.modules.products.models import Product
from app.modules.purchasing.models import (
    GoodReceivedNote,
    PurchasingOrder,
    PurchasingOrderItems,
    PurchasingReturn,
    PurchasingReturnItems,
    Supplier,
)
from app.modules.sales.models import Invoice, InvoiceItems
from app.modules.sales.quotation_models import SalesQuote, SalesQuoteItem
from app.modules.settings.models import Currency, Settings
from app.modules.warehouse.models import ItemTransferNote, ItemTransferNoteItems
from fastapi import HTTPException
from jinja2 import Environment, FileSystemLoader
from sqlalchemy.orm import Session, joinedload

from app.modules.reporting.models import DocumentTemplate
from app.reporting import documents, print_templates


def _format_address(line1, line2, city, state, postal_code) -> str:
    """Join a structured address's parts into a single printable line,
    skipping any that are empty."""
    parts = [line1, line2, city, state, postal_code]
    return ", ".join(p for p in parts if p)


class DocumentReportService:

    def __init__(
        self,
        db: Session,
        template_id: Optional[int] = None,
        preview_template: Optional[DocumentTemplate] = None,
    ):
        """`template_id` picks a print template instead of the default one;
        `preview_template` renders with an unsaved template (template editor preview)."""
        self.db = db
        template_dir = Path(__file__).parent / "templates"
        self.env = Environment(
            loader=FileSystemLoader(str(template_dir)), autoescape=True
        )
        documents.register_filters(self.env)
        self.template_id = template_id
        self.preview_template = preview_template
        self.last_render: Optional[print_templates.RenderResult] = None
        self._resolved: dict = {}

    def _resolve_template(self, doc_key: str, branch_code: Optional[str]) -> print_templates.ResolvedTemplate:
        if self.preview_template is not None:
            return print_templates.ResolvedTemplate(
                self.preview_template,
                print_templates.effective_settings(self.preview_template.settings),
            )
        key = (doc_key, branch_code)
        if key not in self._resolved:
            self._resolved[key] = print_templates.resolve(
                self.db, doc_key, branch_code, self.template_id
            )
        return self._resolved[key]

    def _layout_flag(self, doc_key: str, branch_code: Optional[str], flag: str, value: Optional[bool]) -> bool:
        """A section switch for a print: the request's value, else the template's."""
        if value is not None:
            return value
        return bool(self._resolve_template(doc_key, branch_code).settings[flag])

    def _render(self, doc_key: str, **context) -> str:
        """Render a document through its print template (see print_templates.py)."""
        branch_code = (context.get("branch") or {}).get("branch_code") or None
        context.setdefault("stationery", self._stationery_data_uri() if doc_key == "invoice" else "")
        context.setdefault("generated_at", tz.now().strftime("%Y-%m-%d %H:%M"))
        result = print_templates.render(
            self.env,
            print_templates.DOCUMENT_TYPES[doc_key],
            context,
            self._resolve_template(doc_key, branch_code),
            preview=self.preview_template,
        )
        self.last_render = result
        return result.html

    def _stationery_data_uri(self) -> str:
        """The pre-printed invoice stationery image (background of printable_invoice.html)."""
        try:
            path = Path(__file__).parent / "templates" / "Invoice_background_blue.jpg"
            return "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode("utf-8")
        except OSError:
            return ""

    def _get_company_info(self) -> dict:
        """Company details from Company Settings (no made-up defaults: empty stays empty)."""
        return documents.company_profile(self.db)

    def _get_branch_info(self, branch_code: str) -> dict:
        branch = self.db.query(Branch).filter(Branch.branch_code == branch_code).first()
        if branch:
            return {
                "branch_code": branch.branch_code,
                "branch_name": branch.branch_name,
                "address": getattr(branch, "address", ""),
                "phone": getattr(branch, "telephone", ""),
            }
        return {
            "branch_code": branch_code,
            "branch_name": branch_code,
            "address": "",
            "phone": "",
        }

    def _get_supplier_info(self, supplier_id: int) -> dict:
        supplier = self.db.query(Supplier).filter(Supplier.id == supplier_id).first()
        if supplier:
            return {
                "id": supplier.id,
                "company_name": supplier.company_name or "",
                "mobile_contact_number": supplier.mobile_contact_number or "",
                "home_contact_number": supplier.home_contact_number or "",
                "email": supplier.email or "",
                "address": _format_address(
                    supplier.billing_address_line1, supplier.billing_address_line2,
                    supplier.billing_city, supplier.billing_state, supplier.billing_postal_code,
                ),
            }
        return {
            "id": supplier_id,
            "company_name": f"Supplier #{supplier_id}",
            "mobile_contact_number": "",
            "home_contact_number": "",
            "email": "",
            "address": "",
        }

    def _get_customer_info(self, customer_id: int) -> dict:
        customer = self.db.query(Customer).filter(Customer.id == customer_id).first()
        if customer:
            return {
                "id": customer.id,
                "customer_name": customer.customer_name,
                "mobile_number": customer.mobile_contact_number or "",
                "land_number": customer.home_contact_number or "",
                "email": customer.email or "",
                "address": customer.payment_address or "",
            }
        return {
            "id": customer_id,
            "customer_name": f"Customer #{customer_id}",
            "mobile_number": "",
            "land_number": "",
            "email": "",
            "address": "",
        }

    def _generate_syscode_from_amount(self, amount: float) -> str:
        """
        Generate syscode from paid amount.
        Rounds amount to nearest integer and converts each digit to alphabet (0-A, 1-B, etc).
        
        Example: 1234.56 -> 1235 -> "BCDE"
        
        Args:
            amount: The paid amount as float
            
        Returns:
            String with alphabet characters representing each digit
        """
        # Round to nearest integer
        rounded_amount = round(amount)
        
        # Convert to string to get individual digits
        amount_str = str(abs(int(rounded_amount)))
        
        # Convert each digit to alphabet (0=A, 1=B, 2=C, ..., 9=J)
        cipher = "TMAKEPROFI"
        digit_to_letter = {str(i): cipher[i] for i in range(10)}

        syscode = ''.join(digit_to_letter.get(digit, 'T') for digit in amount_str)

        return syscode if syscode else 'T'  # Return 'T' if amount is 0

    def generate_purchase_order_report(
        self,
        po_id: int,
        show_header: Optional[bool] = None,
        show_discount: Optional[bool] = None,
        show_signatures: Optional[bool] = None,
        custom_remarks: Optional[str] = None,
    ) -> str:
        po = (
            self.db.query(PurchasingOrder)
            .options(joinedload(PurchasingOrder.items))
            .filter(PurchasingOrder.id == po_id)
            .first()
        )

        if not po:
            raise HTTPException(
                status_code=404, detail=f"Purchase Order #{po_id} not found"
            )

        company = self._get_company_info()
        supplier = self._get_supplier_info(po.first_suppliers_id)
        branch = self._get_branch_info(po.branch_code)

        items = []
        subtotal = 0
        for item in po.items:
            product = (
                self.db.query(Product).filter(Product.id == item.product_id).first()
            )
            item_total = (item.quantity or 0) * (item.unit_price or 0)
            items.append(
                {
                    "product_id": item.product_id,
                    "material_id": item.material_id,
                    "product_name": (
                        item.material_name or (product.name if product else f"Product #{item.product_id}")
                    ),
                    "description": getattr(item, "description", "") or "",
                    "remark": item.remark or "",
                    "quantity": item.quantity,
                    "unit_price": item.unit_price or 0,
                    "total": item_total,
                }
            )
            subtotal += item_total

        return self._render(
            "purchase-order",
            doc=documents.build_purchase_order(self.db, po, self.db.get(Supplier, po.first_suppliers_id) if po.first_suppliers_id else None, documents.branch_profile(self.db, po.branch_code), company),
            company=company,
            po={
                "id": po.id,
                "purchasing_order_no": po.purchasing_order_no,
                "purchasing_order_date": (
                    str(po.purchasing_order_date) if po.purchasing_order_date else ""
                ),
                "purchasing_invoice_no": po.purchasing_invoice_no or "",
                "status": po.status or "pending",
                "payment_terms": getattr(po, "payment_terms", "") or "",
                "delivery_terms": getattr(po, "delivery_terms", "") or "",
                "payment_method": getattr(po, "payment_method", "") or "",
                "remarks": po.remarks,
            },
            supplier=supplier,
            branch=branch,
            items=items,
            subtotal=subtotal,
            options={
                "show_header": show_header,
                "show_discount": show_discount,
                "show_signatures": show_signatures,
                "custom_remarks": custom_remarks,
            },
            generated_at=tz.now().strftime("%Y-%m-%d %H:%M:%S"),
        )

    def generate_grn_report(
        self,
        grn_id: int,
        show_header: Optional[bool] = None,
        show_discount: Optional[bool] = None,
        show_signatures: Optional[bool] = None,
        custom_remarks: Optional[str] = None,
    ) -> str:

        grn = (
            self.db.query(GoodReceivedNote)
            .filter(GoodReceivedNote.id == grn_id)
            .first()
        )

        if not grn:
            raise HTTPException(status_code=404, detail=f"GRN #{grn_id} not found")

        po = (
            self.db.query(PurchasingOrder)
            .filter(PurchasingOrder.id == grn.purchasingorders_id)
            .first()
            if grn.purchasingorders_id
            else None
        )

        company = self._get_company_info()
        supplier_id = po.first_suppliers_id if po else None
        supplier = self._get_supplier_info(supplier_id) if supplier_id else {}
        branch = self._get_branch_info(grn.branch_code)

        from sqlalchemy.orm import joinedload

        stock_items = (
            self.db.query(SalesStock)
            .options(
                joinedload(SalesStock.product),
                joinedload(SalesStock.purchasing_order_item),
            )
            .filter(SalesStock.good_received_note_id == grn_id)
            .all()
        )

        items = []
        total_quantity = 0
        total_value = 0

        for stock in stock_items:

            unit_price = (
                float(stock.purchasing_order_item.unit_price)
                if stock.purchasing_order_item
                else 0
            )
            product_name = (
                stock.product.name if stock.product else (
                    stock.material.name if stock.material else f"Product #{stock.product_id}")
            )
            items.append(
                {
                    "product_id": stock.product_id,
                    "product_name": product_name,
                    "barcode": stock.barcode,
                    "quantity": stock.quantity or 1,
                    "unit_price": unit_price,
                    "warranty_month": stock.warranty_month or "-",
                    "status": stock.status,
                }
            )
            total_quantity += stock.quantity or 1
            total_value += unit_price * (stock.quantity or 1)

        return self._render(
            "grn",
            doc=documents.build_grn(self.db, grn, po, self.db.get(Supplier, supplier_id) if supplier_id else None, documents.branch_profile(self.db, grn.branch_code), company),
            company=company,
            grn={
                "id": grn.id,
                "good_received_no": grn.good_received_no,
                "added_date": str(grn.added_date) if grn.added_date else "",
                "branch_code": grn.branch_code,
                "received_by": getattr(grn, "received_by", None),
                "remarks": getattr(grn, "remarks", None),
            },
            po={
                "purchasing_order_no": po.purchasing_order_no if po else "N/A",
                "purchasing_order_date": str(po.purchasing_order_date) if po else "N/A",
                "purchasing_invoice_no": po.purchasing_invoice_no if po else "N/A",
            },
            supplier=supplier,
            branch=branch,
            items=items,
            total_quantity=total_quantity,
            total_value=total_value,
            options={
                "show_header": show_header,
                "show_discount": show_discount,
                "show_signatures": show_signatures,
                "custom_remarks": custom_remarks,
            },
            generated_at=tz.now().strftime("%Y-%m-%d %H:%M:%S"),
        )

    def generate_purchase_return_report(
        self,
        return_id: int,
        show_header: Optional[bool] = None,
        show_discount: Optional[bool] = None,
        show_signatures: Optional[bool] = None,
        custom_remarks: Optional[str] = None,
    ) -> str:

        purchase_return = (
            self.db.query(PurchasingReturn)
            .options(
                joinedload(PurchasingReturn.items).joinedload(
                    PurchasingReturnItems.product
                ),
                joinedload(PurchasingReturn.items).joinedload(
                    PurchasingReturnItems.sales_stock
                ),
            )
            .filter(PurchasingReturn.id == return_id)
            .first()
        )

        if not purchase_return:
            raise HTTPException(
                status_code=404, detail=f"Purchase Return #{return_id} not found"
            )

        grn = (
            self.db.query(GoodReceivedNote)
            .filter(GoodReceivedNote.id == purchase_return.goodreceivednote_id)
            .first()
            if purchase_return.goodreceivednote_id
            else None
        )

        po = None
        if grn and grn.purchasingorders_id:
            po = (
                self.db.query(PurchasingOrder)
                .filter(PurchasingOrder.id == grn.purchasingorders_id)
                .first()
            )

        company = self._get_company_info()
        supplier_id = (
            po.first_suppliers_id
            if po
            else (
                purchase_return.supplier_id
                if hasattr(purchase_return, "supplier_id")
                else None
            )
        )
        supplier = self._get_supplier_info(supplier_id) if supplier_id else {}
        branch = self._get_branch_info(purchase_return.branch_code)

        items = []
        total_quantity = 0
        total_value = 0

        for item in purchase_return.items:
            unit_price = item.purchasing_price or 0
            qty = item.quantity or 1
            product_name = (
                item.product.name if item.product else (
                    item.material.name if item.material else f"Product #{item.product_id}")
            )
            # Batch/none lots have no barcode: show the batch and quantity instead.
            batch_no = item.sales_stock.batch_no if item.sales_stock else None
            barcode_label = item.barcode or (
                f"{'Batch ' + batch_no if batch_no else 'Lot'} x {qty}"
            )
            stock_status = item.sales_stock.status if item.sales_stock else "unknown"
            branch_code = (
                item.sales_stock.branch_code
                if item.sales_stock
                else purchase_return.branch_code
            )
            added_date = (
                str(item.added_date)
                if hasattr(item, "added_date") and item.added_date
                else ""
            )

            items.append(
                {
                    "product_id": item.product_id,
                    "product_name": product_name,
                    "barcode": barcode_label,
                    "branch_code": branch_code,
                    "purchasing_price": unit_price,
                    "status": stock_status,
                    "added_date": added_date,
                }
            )
            total_quantity += qty
            total_value += unit_price * qty

        return self._render(
            "purchase-return",
            doc=documents.build_purchase_return(self.db, purchase_return, grn, po, self.db.get(Supplier, supplier_id) if supplier_id else None, documents.branch_profile(self.db, purchase_return.branch_code), company),
            company=company,
            return_data={
                "id": purchase_return.id,
                "purchasing_return_no": purchase_return.purchasing_return_no,
                "branch_code": purchase_return.branch_code,
                "added_date": (
                    str(purchase_return.added_date)
                    if purchase_return.added_date
                    else ""
                ),
                "status": purchase_return.status,
                "is_approved": purchase_return.status == "approved",
                "approved_date": (
                    str(purchase_return.approved_date)
                    if purchase_return.approved_date
                    else None
                ),
                "remark": purchase_return.remark,
            },
            grn={"good_received_no": grn.good_received_no if grn else "N/A"},
            po={
                "purchasing_order_no": po.purchasing_order_no if po else "N/A",
                "purchasing_order_date": str(po.purchasing_order_date) if po else "N/A",
            },
            supplier=supplier,
            branch=branch,
            items=items,
            total_quantity=total_quantity,
            total_value=total_value,
            options={
                "show_header": show_header,
                "show_discount": show_discount,
                "show_signatures": show_signatures,
                "custom_remarks": custom_remarks,
            },
            generated_at=tz.now().strftime("%Y-%m-%d %H:%M:%S"),
        )

    def generate_quotation_report(
        self,
        quote_id: int,
        show_header: Optional[bool] = None,
        show_discount: Optional[bool] = None,
        show_signatures: Optional[bool] = None,
        custom_remarks: Optional[str] = None,
    ) -> str:
        quote = (
            self.db.query(SalesQuote)
            .options(joinedload(SalesQuote.items))
            .filter(SalesQuote.id == quote_id)
            .first()
        )

        if not quote:
            raise HTTPException(
                status_code=404, detail=f"Quotation #{quote_id} not found"
            )

        company = self._get_company_info()
        customer = self._get_customer_info(quote.customer_id)
        branch = self._get_branch_info(quote.branch_code)

        items = []
        subtotal = 0
        total_discount = 0

        for item in quote.items:
            product = (
                self.db.query(Product).filter(Product.id == item.product_id).first()
            )

            # Calculate item totals
            quantity = item.quantity or 0
            unit_price = float(item.selling_price or 0)
            base_total = quantity * unit_price

            # Discount
            discount_percent = float(item.discount_percentage or 0)
            discount_amount = base_total * (discount_percent / 100)

            line_total = base_total - discount_amount

            items.append(
                {
                    "product_id": item.product_id,
                    "product_name": (
                        product.name if product else f"Product #{item.product_id}"
                    ),
                    "description": getattr(item, "description", "") or "",
                    "quantity": quantity,
                    "selling_price": unit_price,
                    "discount_percentage": discount_percent,
                    "discount_amount": discount_amount,
                    "warrenty_month": item.warrenty_month,
                    "total_amount": line_total,
                }
            )

            subtotal += base_total
            total_discount += discount_amount

        final_total = subtotal - total_discount

        return self._render(
            "quotation",
            doc=documents.build_quotation(self.db, quote, self.db.get(Customer, quote.customer_id) if quote.customer_id else None, company, show_discount=self._layout_flag("quotation", quote.branch_code, "show_discount", show_discount)),
            company=company,
            quote={
                "id": quote.id,
                "quote_no": quote.quote_no,
                "created_date": str(quote.created_date) if quote.created_date else "",
                "valid_until": str(quote.valid_until) if quote.valid_until else "",
                "status": quote.status or "draft",
                "branch_code": quote.branch_code,
                "is_estimate": quote.is_estimate,
                "remarks": quote.remarks,
                "customer_notes": quote.customer_notes,
            },
            customer=customer,
            branch=branch,
            items=items,
            totals={
                "subtotal": subtotal,
                "discount": total_discount,
                "total_amount": final_total,
            },
            options={
                "show_header": show_header,
                "show_discount": show_discount,
                "show_signatures": show_signatures,
                "custom_remarks": custom_remarks,
            },
            generated_at=tz.now().strftime("%Y-%m-%d %H:%M:%S"),
        )

    def generate_invoice_report(
        self,
        invoice_id: int,
        show_header: Optional[bool] = None,
        show_discount: Optional[bool] = None,
        show_signatures: Optional[bool] = None,
        custom_remarks: Optional[str] = None,
    ) -> str:
        invoice = (
            self.db.query(Invoice)
            .options(joinedload(Invoice.items).joinedload(InvoiceItems.product))
            .filter(Invoice.id == invoice_id)
            .first()
        )

        if not invoice:
            raise HTTPException(
                status_code=404, detail=f"Invoice #{invoice_id} not found"
            )

        company = self._get_company_info()
        customer = self._get_customer_info(invoice.customer_id)
        branch = self._get_branch_info(invoice.branch_code)

        # Fetch agent commission amount
        commission = self.db.query(CustomerAgentCommission).filter(
            CustomerAgentCommission.invoice_id == invoice.id
        ).first()
        agent_commission_amount = commission.commission_amount if commission else 0

        show_discount = self._layout_flag("invoice", invoice.branch_code, "show_discount", show_discount)
        item_arrangement = OrderedDict()

        for item in invoice.items:
            _discount_percentage = item.discount_percent or 0 if show_discount else 0
            item_group_key = (item.product_id, item.selling_price, item.warrenty_month, _discount_percentage)
            if not item_arrangement.get(item_group_key, []):
                _product = item.product.name if item.product and item.product.name else f"Product #{item.product_id}"
                _product_category = item.product.category.name if item.product and item.product.category else ""
                _product_brand = item.product.brand.brand_name if item.product and item.product.brand else ""
                _discount_txt = f" ({_discount_percentage}% Discount)" if _discount_percentage else ""
                _product_full_description = ' '.join([_product_category, _product_brand, _product, _discount_txt]).strip()    
                item_arrangement[item_group_key] = [
                    len(item_arrangement) + 1, # Item No (will be updated later)
                    _product_full_description, # Invoice description
                    item.warrenty_month,
                    0, # Invoice quantity
                    item.selling_price,
                    0, #Total price
                ]
            _barcode = item.barcode or ""
            if _barcode:
                item_arrangement[item_group_key][1] += '\n' + _barcode
            item_arrangement[item_group_key][3] += item.quantity or 0
            item_arrangement[item_group_key][5] += item.line_total or (item.quantity * item.selling_price)
            

        items = [list([str(_item) for _item in item]) for item in item_arrangement.values()]

        # Process payment methods for breakdown
        payments = []
        if invoice.cash_amount > 0:
            payments.append({"method": "Cash", "amount": invoice.cash_amount})
        if invoice.card_visa_amount > 0:
            payments.append({"method": "Visa Card", "amount": invoice.card_visa_amount})
        if invoice.card_mastercard_amount > 0:
            payments.append(
                {"method": "Mastercard", "amount": invoice.card_mastercard_amount}
            )
        if invoice.card_amex_amount > 0:
            payments.append({"method": "Amex", "amount": invoice.card_amex_amount})
        if invoice.cheque_amount > 0:
            payments.append({"method": "Cheque", "amount": invoice.cheque_amount})
        if invoice.bank_transfer_amount > 0:
            payments.append(
                {"method": "Bank Transfer", "amount": invoice.bank_transfer_amount}
            )
        if invoice.credit_amount > 0:
            payments.append({"method": "Credit", "amount": invoice.credit_amount})

        # M9: make the printed lines foot. Lines (already net of each line's own discount) -> less tax included in
        # the prices -> coupon -> header discount -> tax -> service charge -> voucher / credit note / advance = grand total.
        from decimal import Decimal as _D
        from app.core.money import money as _money

        lines_total = _money(sum((_D(str(i.line_total if i.line_total is not None else (i.quantity or 0) * (i.selling_price or 0))) for i in invoice.items), _D("0")))
        tax_rate = _D(str(invoice.tax_rate or 0))
        tax_amount = _money(invoice.tax_amount or 0)
        coupon_amount = _money(invoice.cupon_amount or 0)
        header_discount = _money(invoice.discount_amount or 0)
        service_charge = _money(invoice.service_charge_amount or 0)
        voucher_amount = _money(invoice.gift_voucher_amount or 0)
        credit_note_amount = _money(invoice.credit_note_amount or 0)
        grand_total = _money(invoice.grand_total or 0)
        item_discount_total = _money(sum((_D(str(i.discount_amount or 0)) for i in invoice.items), _D("0")))
        tax_included = _D("0.00")
        if invoice.is_tax_invoice and tax_rate > 0:
            tax_included = _money(lines_total - _money(lines_total / (_D("1") + tax_rate / _D("100"))))
        after_tax = _money(lines_total - tax_included - coupon_amount - header_discount + tax_amount)
        advance_amount = _money(after_tax + service_charge - voucher_amount - credit_note_amount - grand_total)
        if advance_amount < _D("0.01"):
            advance_amount = _D("0.00")

        adjustments = []

        def _adj(label, value, sign):
            if value and value > 0:
                adjustments.append({"label": label, "amount": f"{'-' if sign < 0 else '+'}{value:,.2f}"})

        _adj("Tax included in prices", tax_included, -1)
        _adj("Coupon", coupon_amount, -1)
        _adj("Discount", header_discount, -1)
        _adj("Gift voucher", voucher_amount, -1)
        _adj("Credit note", credit_note_amount, -1)
        _adj("Advance", advance_amount, -1)

        return self._render(
            "invoice",
            doc=documents.build_invoice(self.db, invoice, self.db.get(Customer, invoice.customer_id) if invoice.customer_id else None, company, show_discount=show_discount),
            company=company,
            invoice={
                # A VAT invoice is a tax invoice whether prices include VAT or not
                # (is_tax_invoice only means "prices include tax").
                "pageType":       'TAX INVOICE' if (invoice.tax_amount or 0) > 0 or invoice.is_tax_invoice else '',
                "invoiceNo":      invoice.invoice_no,
                "soNo":           invoice.credit_payment_id if invoice.credit_payment_id else '',
                "date":           invoice.created_date.strftime("%d %b %Y") if invoice.created_date else "",
                "time":           invoice.created_at.strftime("%I:%M %p") if invoice.created_at else "",
                "terms":          '', 
                "ourRefPoNo":     '', 
                "ourRefPoDate":   '', 
                "repCode":        invoice.customer_agent_id or invoice.sale_rep_id or '',
                "sysCode":        self._generate_syscode_from_amount(agent_commission_amount),
                "customerCode":   invoice.customer_id or '',
                "customerName":   customer.get("customer_name", ""),
                "customerAddress": f"{customer.get('customer_address', '') + ' ' + customer.get('email', '')}".strip(),
                "customerContact": f"{customer.get('mobile_number', '') + '  ' + customer.get('land_number', '')}".strip(),
                "chequeBankName": '', #TODO
                "chequeAmount":   invoice.cheque_amount or '',
                "chequeDate":     invoice.cheque_date.strftime("%d %b %Y") if invoice.cheque_date else '',
                "subTotal":       lines_total,  # gross: the sum of the printed lines
                "subTotalNet":    _money(invoice.subtotal or 0),  # stored subtotal, net of header discount / coupon
                "itemDiscountTotal": item_discount_total,  # already inside the printed line totals
                "headerDiscountAmount": header_discount,
                "couponAmountPrinted": coupon_amount,
                "creditNoteAmount": credit_note_amount,
                "advanceAmount":  advance_amount,
                "taxIncludedAmount": tax_included,
                "adjustments":    adjustments,
                "vat":            invoice.tax_amount,
                "btt":            invoice.service_charge_amount,
                "netTotal":       invoice.grand_total,
                #TODO: NIY
                "paymentMethod": invoice.payment_method.replace("_", " ").title(),
                "discountAmount": invoice.discount_amount,
                "cuponAmount": invoice.cupon_amount,
                "giftVoucherAmount": invoice.gift_voucher_amount,
                "paidAmount": invoice.paid_amount,
                "balanceDue": invoice.balance_due,
            },
            customer=customer,
            branch=branch,
            items=items,
            payments=payments, #TODO: NIY - need to add payment method breakdown to invoice model
            options={
                "show_header": show_header,
                "show_discount": show_discount,
                "show_signatures": show_signatures,
                "custom_remarks": custom_remarks,
            },
            generated_at=tz.now().strftime("%Y-%m-%d %H:%M:%S"),
        )

    def generate_payroll_report(
        self,
        period: Optional[str] = None,
        show_header: Optional[bool] = None,
        show_discount: Optional[bool] = None,
        show_signatures: Optional[bool] = None,
        custom_remarks: Optional[str] = None,
    ) -> str:
        """Payroll summary of the payroll run for a month (`period` = YYYY-MM, default this month)."""
        today = tz.today()
        year, month = today.year, today.month
        if period:
            try:
                year, month = (int(x) for x in period.strip()[:7].split("-"))
                date(year, month, 1)
            except (ValueError, TypeError):
                raise HTTPException(status_code=422, detail="period must be YYYY-MM")

        company = self._get_company_info()
        doc = documents.build_payroll(self.db, year, month, company)
        rows = doc["lines"]
        return self._render(
            "payroll",
            doc=doc,
            company=company,
            period=doc["number"],
            employees=[{"name": r["description"], "salary": float(r["basic"]), "allowances": float(r["allowances"]),
                        "deductions": float(r["epf"] + r["apit"] + r["other"]), "net_pay": float(r["net"])} for r in rows],
            total_salary=float(sum((r["basic"] for r in rows), 0)),
            total_deductions=float(sum((r["epf"] + r["apit"] + r["other"] for r in rows), 0)),
            total_net_pay=float(sum((r["net"] for r in rows), 0)),
            options={
                "show_header": show_header,
                "show_discount": show_discount,
                "show_signatures": show_signatures,
                "custom_remarks": custom_remarks,
            },
            generated_at=tz.now().strftime("%Y-%m-%d %H:%M"),
        )

    def generate_payslip_report(
        self,
        payroll_id: int,
        show_header: Optional[bool] = None,
        show_signatures: Optional[bool] = None,
        custom_remarks: Optional[str] = None,
    ) -> str:
        """One employee's payslip (payroll record id)."""
        company = self._get_company_info()
        doc, p, e, name, period = documents.build_payslip(self.db, payroll_id, company)
        return self._render(
            "payslip",
            doc=doc,
            company=company,
            payslip={"id": p.id, "employee_id": e.employee_id, "employee_name": name, "period": period,
                     "gross_salary": float(p.gross_salary or 0), "total_deductions": float(p.total_deductions or 0),
                     "net_salary": float(p.net_salary or 0)},
            options={"show_header": show_header, "show_signatures": show_signatures, "custom_remarks": custom_remarks},
            generated_at=tz.now().strftime("%Y-%m-%d %H:%M"),
        )

    def generate_credit_note_report(
        self,
        sale_return_id: int,
        show_header: Optional[bool] = None,
        show_signatures: Optional[bool] = None,
        custom_remarks: Optional[str] = None,
    ) -> str:
        """Generate a credit note report for a sale return."""
        from app.modules.sales.models import SaleReturn, SaleReturnItems

        sale_return = (
            self.db.query(SaleReturn)
            .options(joinedload(SaleReturn.items), joinedload(SaleReturn.invoice))
            .filter(SaleReturn.id == sale_return_id)
            .first()
        )

        if not sale_return:
            raise HTTPException(
                status_code=404, detail=f"Sale Return #{sale_return_id} not found"
            )

        # Only generate credit note for processed returns
        if sale_return.status != "processed":
            raise HTTPException(
                status_code=400,
                detail=f"Credit note can only be generated for processed returns. Current status: {sale_return.status}",
            )

        company = self._get_company_info()
        customer = (
            self._get_customer_info(sale_return.invoice.customer_id)
            if sale_return.invoice
            else {}
        )
        branch = self._get_branch_info(sale_return.branch_code)

        # Get processed by user name
        processed_by_name = None
        if sale_return.processed_by:
            from app.auth.models import User

            user = (
                self.db.query(User).filter(User.id == sale_return.processed_by).first()
            )
            if user:
                processed_by_name = (
                    f"{user.first_name} {user.last_name}".strip() or user.username
                )

        items = []
        subtotal = 0

        for item in sale_return.items:
            product = (
                self.db.query(Product).filter(Product.id == item.product_id).first()
            )

            quantity = item.quantity or 1
            return_price = float(item.return_price or 0)
            total_amount = quantity * return_price

            items.append(
                {
                    "product_id": item.product_id,
                    "product_name": (
                        product.name if product else f"Product #{item.product_id}"
                    ),
                    "barcode": item.barcode,
                    "quantity": quantity,
                    "sold_price": float(item.sold_price or 0),
                    "return_price": return_price,
                    "condition": item.condition or "good",
                    "restockable": item.restockable,
                    "total_amount": total_amount,
                }
            )

            subtotal += total_amount

        return self._render(
            "credit-note",
            doc=documents.build_credit_note(self.db, sale_return, self.db.get(Customer, sale_return.invoice.customer_id) if sale_return.invoice and sale_return.invoice.customer_id else None, company),
            company=company,
            credit_note={
                "id": sale_return.id,
                "sale_return_no": sale_return.sale_return_no,
                "added_date": (
                    str(sale_return.added_date) if sale_return.added_date else ""
                ),
                "status": sale_return.status or "pending",
                "branch_code": sale_return.branch_code,
                "return_reason": sale_return.return_reason,
                "remark": sale_return.remark,
                "payment_method": sale_return.payment_method or "credit_note",
                "refund_date": (
                    str(sale_return.refund_date) if sale_return.refund_date else None
                ),
                "refund_reference": sale_return.refund_reference,
                "processed_by_name": processed_by_name,
            },
            invoice={
                "invoice_no": (
                    sale_return.invoice.invoice_no if sale_return.invoice else "N/A"
                )
            },
            customer=customer,
            branch=branch,
            items=items,
            totals={
                "subtotal": subtotal,
                "tax_refund": float(sale_return.tax_refund or 0),
                "total_refund": float(sale_return.total_refund or 0),
            },
            options={
                "show_header": show_header,
                "show_signatures": show_signatures,
                "custom_remarks": custom_remarks,
            },
            generated_at=tz.now().strftime("%Y-%m-%d %H:%M:%S"),
        )

    def generate_expense_report(
        self,
        expense_id: int,
        show_header: Optional[bool] = None,
        show_signatures: Optional[bool] = None,
        custom_remarks: Optional[str] = None,
    ) -> str:
        """Generate a printable expense report."""
        expense = self.db.query(Expenses).filter(Expenses.id == expense_id).first()

        if not expense:
            raise HTTPException(
                status_code=404, detail=f"Expense #{expense_id} not found"
            )

        company = self._get_company_info()
        branch = self._get_branch_info(expense.branch_code)

        return self._render(
            "expense",
            doc=documents.build_expense(self.db, expense, documents.branch_profile(self.db, expense.branch_code), company),
            company=company,
            expense={
                "id": expense.id,
                "expenses_no": expense.expenses_no,
                "expense_type": expense.expense_type or "operational",
                "expense_category": expense.expense_category or "miscellaneous",
                "expenses_method": expense.expenses_method or "",
                "expense_amount": float(expense.expense_amount or 0),
                "expense_date": (
                    str(expense.expense_date) if expense.expense_date else ""
                ),
                "created_date": (
                    str(expense.created_date) if expense.created_date else ""
                ),
                "vendor_name": expense.vendor_name,
                "description": expense.description,
                "receipt_number": expense.receipt_number,
                "bill_reference": expense.bill_reference,
                "remarks": expense.remarks,
                "branch_code": expense.branch_code,
                "status": expense.status or "pending",
                "approved_date": (
                    str(expense.approved_date) if expense.approved_date else None
                ),
                "account_code": expense.account_code,
                "payment_status": expense.payment_status,
                "payment_date": (
                    str(expense.payment_date) if expense.payment_date else None
                ),
                "payment_method": expense.payment_method,
                "payment_reference": expense.payment_reference,
            },
            branch=branch,
            options={
                "show_header": show_header,
                "show_signatures": show_signatures,
                "custom_remarks": custom_remarks,
            },
            generated_at=tz.now().strftime("%Y-%m-%d %H:%M:%S"),
        )

    def generate_itn_report(
        self,
        itn_id: int,
        show_header: Optional[bool] = None,
        show_signatures: Optional[bool] = None,
        custom_remarks: Optional[str] = None,
    ) -> str:
        """Generate a printable Item Transfer Note report."""
        itn = (
            self.db.query(ItemTransferNote)
            .options(
                joinedload(ItemTransferNote.items).joinedload(
                    ItemTransferNoteItems.product
                ),
                joinedload(ItemTransferNote.from_location),
                joinedload(ItemTransferNote.to_location),
            )
            .filter(ItemTransferNote.id == itn_id)
            .first()
        )

        if not itn:
            raise HTTPException(
                status_code=404, detail=f"Item Transfer Note #{itn_id} not found"
            )

        company = self._get_company_info()
        branch = self._get_branch_info(itn.branch_code)

        from_loc = itn.from_location
        to_loc = itn.to_location

        items = []
        total_quantity = 0
        for item in itn.items:
            product = item.product
            items.append(
                {
                    "product_code": (
                        product.product_code
                        if product and hasattr(product, "product_code")
                        else ""
                    ),
                    "product_name": (
                        product.name if product else f"Product #{item.product_id}"
                    ),
                    "barcode": item.barcode or "",
                    "quantity": item.quantity or 1,
                    "uom": getattr(product, "uom", "") or "" if product else "",
                    "remarks": item.remark or "",
                }
            )
            total_quantity += item.quantity or 1

        return self._render(
            "item-transfer-note",
            doc=documents.build_item_transfer_note(self.db, itn, documents.branch_profile(self.db, from_loc.branch_code if from_loc else itn.branch_code), documents.branch_profile(self.db, to_loc.branch_code if to_loc else None), from_loc, to_loc, company),
            company=company,
            itn={
                "id": itn.id,
                "itn_no": itn.item_transfer_note,
                "transfer_date": str(itn.added_date) if itn.added_date else "",
                "created_date": str(itn.created_date) if itn.created_date else "",
                "branch_code": itn.branch_code,
                "status": itn.status or "pending",
                "remark": itn.remark,
                "remarks": itn.remark,
                "from_warehouse_name": (
                    from_loc.name if from_loc else f"Location #{itn.from_location_id}"
                ),
                "from_warehouse_id": itn.from_location_id,
                "to_warehouse_name": (
                    to_loc.name if to_loc else f"Location #{itn.to_location_id}"
                ),
                "to_warehouse_id": itn.to_location_id,
                "priority": "Normal",
            },
            branch=branch,
            items=items,
            total_quantity=total_quantity,
            options={
                "show_header": show_header,
                "show_signatures": show_signatures,
                "custom_remarks": custom_remarks,
            },
            generated_at=tz.now().strftime("%Y-%m-%d %H:%M:%S"),
        )

    def generate_voucher_report(
        self,
        voucher_id: int,
        show_header: Optional[bool] = None,
        show_signatures: Optional[bool] = None,
        custom_remarks: Optional[str] = None,
    ) -> str:
        """Generate a printable gift voucher report."""
        voucher = (
            self.db.query(CustomerGiftVoucher)
            .options(joinedload(CustomerGiftVoucher.usages))
            .filter(CustomerGiftVoucher.id == voucher_id)
            .first()
        )

        if not voucher:
            raise HTTPException(
                status_code=404, detail=f"Gift Voucher #{voucher_id} not found"
            )

        company = self._get_company_info()
        branch = (
            self._get_branch_info(voucher.branch_code)
            if voucher.branch_code
            else {"branch_name": ""}
        )

        # Build usage history
        usage_history = []
        amount_used = 0
        for usage in voucher.usages:
            inv = self.db.query(Invoice).filter(Invoice.id == usage.invoice_id).first()
            usage_history.append(
                {
                    "date": str(usage.used_date) if usage.used_date else "",
                    "reference": (
                        inv.invoice_no if inv else f"Invoice #{usage.invoice_id}"
                    ),
                    "description": "Voucher redemption",
                    "amount": float(usage.amount_used or 0),
                }
            )
            amount_used += float(usage.amount_used or 0)

        remaining_balance = float(voucher.balance or 0)

        # Calculate expiry date
        expiry_date = None
        if voucher.date and voucher.valid_period_in_months:
            from dateutil.relativedelta import relativedelta

            expiry_date = str(
                voucher.date + relativedelta(months=voucher.valid_period_in_months)
            )

        return self._render(
            "voucher",
            doc=documents.build_voucher(self.db, voucher, usage_history, documents._date(expiry_date), documents.branch_profile(self.db, voucher.branch_code), company),
            company=company,
            voucher={
                "id": voucher.id,
                "voucher_code": voucher.barcode_no,
                "amount": float(voucher.amount or 0),
                "amount_used": amount_used,
                "remaining_balance": remaining_balance,
                "status": voucher.status or "active",
                "issue_date": str(voucher.date) if voucher.date else "",
                "created_date": str(voucher.created_at) if voucher.created_at else "",
                "expiry_date": expiry_date,
                "branch_code": voucher.branch_code or "",
                "customer_name": voucher.customer_name,
                "voucher_type": "Gift",
                "payment_method": voucher.payment_method,
                "purchased_invoice_no": voucher.purchased_invoice_no,
                "remarks": None,
            },
            branch=branch,
            usage_history=usage_history,
            options={
                "show_header": show_header,
                "show_signatures": show_signatures,
                "custom_remarks": custom_remarks,
            },
            generated_at=tz.now().strftime("%Y-%m-%d %H:%M:%S"),
        )

    def generate_journal_entry_report(
        self,
        je_id: int,
        show_header: Optional[bool] = None,
        show_signatures: Optional[bool] = None,
        custom_remarks: Optional[str] = None,
    ) -> str:
        """Generate a printable journal entry report."""
        je = (
            self.db.query(JournalEntry)
            .options(
                joinedload(JournalEntry.lines).joinedload(JournalEntryLine.account)
            )
            .filter(JournalEntry.id == je_id)
            .first()
        )

        if not je:
            raise HTTPException(
                status_code=404, detail=f"Journal Entry #{je_id} not found"
            )

        company = self._get_company_info()
        branch = self._get_branch_info(je.branch_code or "MAIN")

        # Build line items with account info
        lines = []
        for line in sorted(je.lines, key=lambda l: l.line_number):
            account = line.account
            lines.append(
                {
                    "line_number": line.line_number,
                    "account_code": account.account_code if account else "",
                    "account_name": (
                        account.account_name
                        if account
                        else f"Account #{line.account_id}"
                    ),
                    "description": line.description or "",
                    "debit_amount": float(line.debit_amount or 0),
                    "credit_amount": float(line.credit_amount or 0),
                }
            )

        return self._render(
            "journal-entry",
            doc=documents.build_journal_entry(self.db, je, documents.branch_profile(self.db, je.branch_code), company),
            company=company,
            je={
                "id": je.id,
                "journal_entry_no": je.journal_entry_no,
                "entry_date": str(je.entry_date) if je.entry_date else "",
                "posting_date": str(je.posting_date) if je.posting_date else "",
                "entry_type": (je.entry_type or "standard").replace("_", " ").title(),
                "description": je.description or "",
                "total_debit": float(je.total_debit or 0),
                "total_credit": float(je.total_credit or 0),
                "status": je.status or "draft",
                "is_reversed": je.is_reversed or False,
                "fiscal_year": je.fiscal_year,
                "fiscal_period": je.fiscal_period,
                "branch_code": je.branch_code or "",
            },
            lines=lines,
            branch=branch,
            options={
                "show_header": show_header,
                "show_signatures": show_signatures,
                "custom_remarks": custom_remarks,
            },
            generated_at=tz.now().strftime("%Y-%m-%d %H:%M:%S"),
        )


    # ── Manufacturing ────────────────────────────────────────────────────────
    def _production_order(self, order_id: int):
        from app.modules.manufacturing.models import MfgBOM, MfgProductionOrder

        order = self.db.query(MfgProductionOrder).filter(MfgProductionOrder.id == order_id).first()
        if not order:
            raise HTTPException(status_code=404, detail=f"Production order #{order_id} not found")
        bom = self.db.query(MfgBOM).filter(MfgBOM.id == order.bom_id).first()
        return order, bom

    def _order_context(self, order, show_header, show_signatures, custom_remarks) -> dict:
        return dict(
            order={
                "id": order.id, "order_no": order.order_no, "status": order.status,
                "product_name": (order.item.name if order.item else order.product.name if order.product else ""),
                "planned_quantity": order.planned_quantity, "produced_quantity": order.produced_quantity,
                "planned_start_date": str(order.planned_start_date), "planned_end_date": str(order.planned_end_date),
                "branch_code": order.branch_code,
            },
            branch=self._get_branch_info(order.branch_code),
            options={"show_header": show_header, "show_signatures": show_signatures, "custom_remarks": custom_remarks},
        )

    def generate_production_order_report(
        self,
        order_id: int,
        show_header: Optional[bool] = None,
        show_signatures: Optional[bool] = None,
        custom_remarks: Optional[str] = None,
    ) -> str:
        """Printable production (work) order: components, routing, output and cost summary."""
        from app.modules.manufacturing.models import MfgProductionOutput

        order, bom = self._production_order(order_id)
        company = self._get_company_info()
        location = self.db.query(Locations).filter(Locations.id == order.location_id).first() if order.location_id else None
        outputs = []
        for o in (self.db.query(MfgProductionOutput).filter(MfgProductionOutput.order_id == order.id)
                  .order_by(MfgProductionOutput.id).all()):
            serials = [b for (b,) in self.db.query(SalesStock.barcode).filter(
                SalesStock.production_order_id == order.id, SalesStock.added_date == o.receipt_date,
                SalesStock.barcode.isnot(None)).order_by(SalesStock.id)]
            lot = o.batch_no or (f"{serials[0]} ... {serials[-1]}" if len(serials) > 2 else ", ".join(serials))
            loc = self.db.query(Locations).filter(Locations.id == o.location_id).first() if o.location_id else None
            outputs.append({"date": o.receipt_date, "qty": o.quantity, "scrap": o.scrap_quantity,
                            "lot": lot or "-", "location": loc.name if loc else ""})
        return self._render(
            "production-order",
            doc=documents.build_production_order(self.db, order, bom, documents.branch_profile(self.db, order.branch_code),
                                                 location.name if location else None, company, outputs),
            company=company,
            **self._order_context(order, show_header, show_signatures, custom_remarks),
        )

    def generate_job_card_report(
        self,
        order_id: int,
        show_header: Optional[bool] = None,
        show_signatures: Optional[bool] = None,
        custom_remarks: Optional[str] = None,
    ) -> str:
        """Printable job card (shop traveller) for a production order's operations."""
        order, bom = self._production_order(order_id)
        company = self._get_company_info()
        return self._render(
            "job-card",
            doc=documents.build_job_card(self.db, order, bom, documents.branch_profile(self.db, order.branch_code), company),
            company=company,
            **self._order_context(order, show_header, show_signatures, custom_remarks),
        )

    def generate_bom_structure_report(
        self,
        structure_id: int,
        show_header: Optional[bool] = None,
        show_signatures: Optional[bool] = None,
        custom_remarks: Optional[str] = None,
    ) -> str:
        """Printable BOM Structure of a product, the document manufacturing works from. No prices on it."""
        from app.modules.products.bom_structure_models import ProductBomStructure
        from app.modules.products.design_brief_service import design_brief_service

        structure = self.db.query(ProductBomStructure).filter(ProductBomStructure.id == structure_id).first()
        if not structure:
            raise HTTPException(status_code=404, detail=f"BOM structure #{structure_id} not found")
        design_brief_service._attach_names(self.db, structure)
        company = self._get_company_info()
        return self._render(
            "bom-structure",
            doc=documents.build_bom_structure(structure, company),
            company=company,
            bom={"id": structure.id, "status": structure.status, "product_code": structure.product.item_code,
                 "product_name": structure.product.name},
            options={"show_header": show_header, "show_signatures": show_signatures, "custom_remarks": custom_remarks},
        )


def get_document_report_service(
    db: Session,
    template_id: Optional[int] = None,
    preview_template: Optional[DocumentTemplate] = None,
) -> DocumentReportService:

    return DocumentReportService(db, template_id=template_id, preview_template=preview_template)
