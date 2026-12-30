from decimal import Decimal
from app.modules.common.models import Country
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import and_, or_, func, text, Integer
from sqlalchemy.exc import IntegrityError
from typing import List, Optional
from datetime import date, datetime
from . import models, schemas
from app.core.concurrency import next_document_number
from app.core import timezone as tz
from app.common.enums import PurchaseOrderStatus
from app.common.site import MAIN_SITE, doc_prefix

class SupplierRepository:
    def __init__(self, db: Session):
        self.db = db
    
    def get_next_supplier_no(self) -> str:
        """Next sequential display number for the Suppliers grid's first
        column (0001, 0002, ...). Advisory lock serializes concurrent
        creates the same way get_next_po_number does for PO numbers."""
        self.db.execute(text("SELECT pg_advisory_xact_lock(hashtext('supplier_no'))"))
        last_no = self.db.query(func.max(func.cast(models.Supplier.supplier_no, Integer))).scalar() or 0
        return f"{last_no + 1:04d}"

    # create/update/delete only flush — SupplierService owns the transaction
    # and commits once (with the audit row and any credit recalculation), so
    # a failure part-way can't leave half-saved changes behind.
    def create(self, supplier: schemas.SupplierCreate) -> models.Supplier:
        data = supplier.model_dump()
        db_supplier = models.Supplier(
            **data,
            supplier_no=self.get_next_supplier_no(),
            date_joined=tz.now(),
            # A brand-new supplier has no credit used yet, so the full limit
            # is available. (Previously both stayed NULL until the first
            # save or credit event, which broke the deactivate check.)
            initial_credit_amount=data.get("max_credit_limit") or 0,
            left_credit_amount=data.get("max_credit_limit") or 0,
        )
        self.db.add(db_supplier)
        self.db.flush()
        return db_supplier
    
    def get_by_id(self, supplier_id: int) -> Optional[models.Supplier]:
        return self.db.query(models.Supplier).filter(models.Supplier.id == supplier_id).first()

    def lock_for_document(self, *supplier_ids: Optional[int]) -> None:
        """Lock supplier rows before checking they're active and creating a
        document (PO, GRN, payment) against them.

        SupplierService.update_supplier locks the same row before its
        deactivate checks, so a deactivation and a new document for the same
        supplier serialize: no inactive supplier with a fresh pending PO.
        FOR NO KEY UPDATE rather than a shared lock on purpose: these flows go
        on to recalculate the credit balance (FOR UPDATE on the same row), and
        two shared holders both upgrading would deadlock. NO KEY UPDATE still
        makes these requests wait for each other and for a deactivation, but
        doesn't block unrelated inserts elsewhere that merely reference the
        supplier (their FK checks take KEY SHARE). Locked in id order so a PO
        naming two suppliers can't deadlock against another. Callers that
        also lock a PO must lock the PO first (see create_payment)."""
        ids = sorted({sid for sid in supplier_ids if sid})
        if ids:
            (
                self.db.query(models.Supplier.id)
                .filter(models.Supplier.id.in_(ids))
                .order_by(models.Supplier.id)
                .with_for_update(key_share=True)
                .all()
            )
    
    @staticmethod
    def _like(term: Optional[str]) -> Optional[str]:
        """Literal contains-pattern: % _ and \\ in the text are escaped."""
        t = (term or "").strip()
        if not t:
            return None
        return "%" + t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"

    def _filtered(self, *, active=None, country_id=None, search=None, min_credit_limit=None):
        query = self.db.query(models.Supplier)
        if active is not None:
            query = query.filter(models.Supplier.active == active)
        if country_id:
            query = query.filter(models.Supplier.country_id == country_id)
        pat = self._like(search)
        if pat:
            query = query.filter(
                or_(
                    models.Supplier.company_name.ilike(pat, escape="\\"),
                    models.Supplier.email.ilike(pat, escape="\\"),
                    models.Supplier.supplier_no.ilike(pat, escape="\\"),
                )
            )
        if min_credit_limit:
            query = query.filter(models.Supplier.max_credit_limit >= min_credit_limit)
        return query

    def get_all(self, filters: schemas.SupplierListFilter) -> List[models.Supplier]:
        query = self._filtered(
            active=filters.active, country_id=filters.country_id,
            search=filters.search, min_credit_limit=filters.min_credit_limit,
        )
        # Stable order: without one, rows come back in arbitrary order and a
        # skip/limit window can repeat or miss rows.
        return query.order_by(models.Supplier.id.desc()).offset(filters.skip).limit(filters.limit).all()

    SORTS = {
        "supplier_no": (models.Supplier.supplier_no, False),
        "company_name": (models.Supplier.company_name, True),
        "email": (models.Supplier.email, True),
        "mobile_contact_number": (models.Supplier.mobile_contact_number, False),
        "credit_days": (models.Supplier.credit_days, False),
        "lead_time_days": (models.Supplier.lead_time_days, False),
        "default_currency": (models.Supplier.default_currency, False),
        "max_credit_limit": (models.Supplier.max_credit_limit, False),
        "left_credit_amount": (models.Supplier.left_credit_amount, False),
        "active": (models.Supplier.active, False),
    }

    def get_page(self, *, page: int, size: int, q=None, active=None, country_id=None,
                 sort_by=None, order="asc"):
        query = self._filtered(active=active, country_id=country_id, search=q)
        total = query.with_entities(func.count(models.Supplier.id)).scalar() or 0
        if sort_by == "country_name":
            query = query.outerjoin(Country, models.Supplier.country_id == Country.id)
            col, text_sort = Country.name, True
        else:
            col, text_sort = self.SORTS.get(sort_by or "company_name") or self.SORTS["company_name"]
        expr = func.lower(col) if text_sort else col
        expr = expr.desc() if order == "desc" else expr.asc()
        # No explicit sort: newest first.
        ordering = (expr, models.Supplier.id) if sort_by else (models.Supplier.id.desc(),)
        rows = query.order_by(*ordering).offset(page * size).limit(size).all()
        return rows, total

    def find_by_field_value(
        self, field_name: str, value: str, exclude_id: Optional[int] = None
    ) -> Optional[models.Supplier]:
        """Case/whitespace-insensitive lookup used for pre-save uniqueness checks."""
        column = getattr(models.Supplier, field_name)
        query = self.db.query(models.Supplier).filter(
            func.lower(func.trim(column)) == value.strip().lower()
        )
        if exclude_id is not None:
            query = query.filter(models.Supplier.id != exclude_id)
        return query.first()

    def get_average_lead_times(self, supplier_ids: Optional[List[int]] = None) -> dict:
        """Average days between PO placement (added_date) and final GRN (added_date) for completed POs."""
        last_grn = (
            self.db.query(
                models.GoodReceivedNote.purchasingorders_id.label("po_id"),
                func.max(models.GoodReceivedNote.added_date).label("received_at"),
            )
            .group_by(models.GoodReceivedNote.purchasingorders_id)
            .subquery()
        )

        query = (
            self.db.query(
                models.PurchasingOrder.first_suppliers_id.label("supplier_id"),
                func.avg(
                    func.extract("epoch", last_grn.c.received_at - models.PurchasingOrder.added_date)
                ).label("avg_seconds"),
            )
            .join(last_grn, last_grn.c.po_id == models.PurchasingOrder.id)
            .filter(models.PurchasingOrder.status == PurchaseOrderStatus.COMPLETED)
            .group_by(models.PurchasingOrder.first_suppliers_id)
        )
        if supplier_ids is not None:
            query = query.filter(models.PurchasingOrder.first_suppliers_id.in_(supplier_ids))

        return {
            row.supplier_id: round(row.avg_seconds / 86400, 1)
            for row in query.all()
            if row.avg_seconds is not None
        }

    def update(self, supplier_id: int, supplier_update: schemas.SupplierUpdate) -> Optional[models.Supplier]:
        db_supplier = self.get_by_id(supplier_id)
        if db_supplier:
            # expected_updated_at is a concurrency-check field only (see
            # SupplierService.update_supplier) — it isn't a real column.
            update_data = supplier_update.model_dump(exclude_unset=True, exclude={"expected_updated_at", "expected_version"})
            for field, value in update_data.items():
                setattr(db_supplier, field, value)
            self.db.flush()
        return db_supplier

    def delete(self, supplier_id: int) -> bool:
        db_supplier = self.get_by_id(supplier_id)
        if db_supplier:
            self.db.delete(db_supplier)
            self.db.flush()
            return True
        return False

class SupplierPaymentMethodRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_by_supplier(self, supplier_id: int, active_only: bool = False) -> List[models.SupplierPaymentMethod]:
        query = self.db.query(models.SupplierPaymentMethod).filter(
            models.SupplierPaymentMethod.supplier_id == supplier_id
        )
        if active_only:
            query = query.filter(models.SupplierPaymentMethod.active.is_(True))
        return query.order_by(models.SupplierPaymentMethod.is_default.desc(), models.SupplierPaymentMethod.id).all()

    def get_by_id(self, method_id: int) -> Optional[models.SupplierPaymentMethod]:
        return (
            self.db.query(models.SupplierPaymentMethod)
            .filter(models.SupplierPaymentMethod.id == method_id)
            .first()
        )

    def _clear_default(self, supplier_id: int, exclude_id: Optional[int] = None) -> None:
        # Same shape as SupplierProductRepository._clear_preferred: lock the
        # supplier row so concurrent "make default" requests serialize, and
        # don't commit — the clear and the caller's insert/update must land
        # together, or a failure in between leaves no default at all.
        # uq_supplier_payment_method_default (s67) is the database backstop.
        # FOR NO KEY UPDATE (key_share=True), not FOR UPDATE: it still
        # serializes these requests, but doesn't block inserts elsewhere that
        # merely reference the supplier (their FK checks take FOR KEY SHARE).
        self.db.query(models.Supplier.id).filter(
            models.Supplier.id == supplier_id
        ).with_for_update(key_share=True).first()
        query = self.db.query(models.SupplierPaymentMethod).filter(
            models.SupplierPaymentMethod.supplier_id == supplier_id,
            models.SupplierPaymentMethod.is_default.is_(True),
        )
        if exclude_id is not None:
            query = query.filter(models.SupplierPaymentMethod.id != exclude_id)
        query.update({"is_default": False}, synchronize_session=False)

    def _commit_method(self) -> None:
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            from fastapi import HTTPException, status
            from app.common.concurrency import integrity_error_detail, is_unique_violation

            if not is_unique_violation(exc):
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=integrity_error_detail(exc))

            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The default payment method was changed by someone else at the same time. Refresh and try again.",
            )

    def create(self, supplier_id: int, data: schemas.SupplierPaymentMethodCreate) -> models.SupplierPaymentMethod:
        values = data.model_dump()
        if not values.get("active", True):
            values["is_default"] = False  # an inactive method can't be the default
        if values["is_default"]:
            self._clear_default(supplier_id)
        db_method = models.SupplierPaymentMethod(supplier_id=supplier_id, **values)
        self.db.add(db_method)
        self._commit_method()
        self.db.refresh(db_method)
        return db_method

    def update(
        self, method_id: int, data: schemas.SupplierPaymentMethodUpdate
    ) -> Optional[models.SupplierPaymentMethod]:
        db_method = self.get_by_id(method_id)
        if not db_method:
            return None
        update_data = data.model_dump(exclude_unset=True)
        if update_data.get("active") is False:
            update_data["is_default"] = False  # an inactive method can't be the default
        if update_data.get("is_default"):
            self._clear_default(db_method.supplier_id, exclude_id=db_method.id)
        for field, value in update_data.items():
            setattr(db_method, field, value)
        self._commit_method()
        self.db.refresh(db_method)
        return db_method

class SupplierContactPersonRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_by_supplier(self, supplier_id: int, active_only: bool = False) -> List[models.SupplierContactPerson]:
        query = self.db.query(models.SupplierContactPerson).filter(
            models.SupplierContactPerson.supplier_id == supplier_id
        )
        if active_only:
            query = query.filter(models.SupplierContactPerson.active.is_(True))
        return query.order_by(models.SupplierContactPerson.id).all()

    def get_by_id(self, contact_id: int) -> Optional[models.SupplierContactPerson]:
        return (
            self.db.query(models.SupplierContactPerson)
            .filter(models.SupplierContactPerson.id == contact_id)
            .first()
        )

    def find_by_field_value(
        self, field_name: str, value: str, exclude_id: Optional[int] = None
    ) -> Optional[models.SupplierContactPerson]:
        """Case/whitespace-insensitive lookup used for pre-save uniqueness checks.
        Scoped across all suppliers' contact persons, not just one supplier —
        an ID card/passport number identifies one real person system-wide."""
        column = getattr(models.SupplierContactPerson, field_name)
        query = self.db.query(models.SupplierContactPerson).filter(
            func.lower(func.trim(column)) == value.strip().lower()
        )
        if exclude_id is not None:
            query = query.filter(models.SupplierContactPerson.id != exclude_id)
        return query.first()

    # Unique index (alembic s67) → message, for when two concurrent saves both
    # pass SupplierContactPersonService's pre-check.
    _UNIQUE_MESSAGES = {
        "uq_supplier_contact_id_card": "This ID card number is already used by another contact person.",
        "uq_supplier_contact_passport": "This passport number is already used by another contact person.",
        "uq_supplier_contact_email": "This email is already used by another contact person.",
    }

    def _commit_contact(self) -> None:
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            from fastapi import HTTPException, status
            from app.common.concurrency import integrity_error_detail, is_unique_violation

            if not is_unique_violation(exc):
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=integrity_error_detail(exc))
            raw = str(getattr(exc, "orig", exc))
            detail = next(
                (msg for name, msg in self._UNIQUE_MESSAGES.items() if name in raw),
                "This contact person duplicates an existing one.",
            )
            # 400, not 409: the page treats 409 as "record changed elsewhere".
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)

    def create(self, supplier_id: int, data: schemas.SupplierContactPersonCreate) -> models.SupplierContactPerson:
        db_contact = models.SupplierContactPerson(supplier_id=supplier_id, **data.model_dump())
        self.db.add(db_contact)
        self._commit_contact()
        self.db.refresh(db_contact)
        return db_contact

    def update(
        self, contact_id: int, data: schemas.SupplierContactPersonUpdate
    ) -> Optional[models.SupplierContactPerson]:
        db_contact = self.get_by_id(contact_id)
        if not db_contact:
            return None
        update_data = data.model_dump(exclude_unset=True)
        for field, value in update_data.items():
            setattr(db_contact, field, value)
        self._commit_contact()
        self.db.refresh(db_contact)
        return db_contact

class SupplierProductRepository:
    def __init__(self, db: Session):
        self.db = db

    def _stamp_display_fields(self, rows: List[models.SupplierProduct]) -> List[models.SupplierProduct]:
        """Attach product/supplier display fields as dynamic attributes, in one
        batched query each, so the schema (from_attributes=True) can read them
        without N+1 queries or a full ORM relationship load."""
        from app.modules.products.models import Product

        product_ids = {r.product_id for r in rows}
        supplier_ids = {r.supplier_id for r in rows}

        products_by_id = {}
        if product_ids:
            products_by_id = {
                p.id: p for p in self.db.query(Product).filter(Product.id.in_(product_ids)).all()
            }
        suppliers_by_id = {}
        if supplier_ids:
            suppliers_by_id = {
                s.id: s for s in self.db.query(models.Supplier).filter(models.Supplier.id.in_(supplier_ids)).all()
            }

        for row in rows:
            product = products_by_id.get(row.product_id)
            supplier = suppliers_by_id.get(row.supplier_id)
            row.product_name = product.name if product else None
            row.product_item_code = product.item_code if product else None
            row.supplier_company_name = supplier.company_name if supplier else None
        return rows

    def get_by_supplier(self, supplier_id: int) -> List[models.SupplierProduct]:
        rows = (
            self.db.query(models.SupplierProduct)
            .filter(models.SupplierProduct.supplier_id == supplier_id)
            .order_by(models.SupplierProduct.is_preferred.desc(), models.SupplierProduct.id)
            .all()
        )
        return self._stamp_display_fields(rows)

    def get_by_product(self, product_id: int) -> List[models.SupplierProduct]:
        rows = (
            self.db.query(models.SupplierProduct)
            .filter(models.SupplierProduct.product_id == product_id)
            .order_by(models.SupplierProduct.is_preferred.desc(), models.SupplierProduct.id)
            .all()
        )
        return self._stamp_display_fields(rows)

    def get_preferred_for_products(self, product_ids: List[int]) -> dict:
        """The preferred supplier's company name per product, in one query —
        for list endpoints that need to show it per row without N+1 queries.
        is_preferred is scoped one-per-product (see _clear_preferred), so a
        plain filter is enough, no DISTINCT ON needed."""
        if not product_ids:
            return {}

        rows = (
            self.db.query(models.SupplierProduct.product_id, models.Supplier.company_name)
            .join(models.Supplier, models.Supplier.id == models.SupplierProduct.supplier_id)
            .filter(
                models.SupplierProduct.product_id.in_(product_ids),
                models.SupplierProduct.is_preferred.is_(True),
            )
            .all()
        )
        return {product_id: company_name for product_id, company_name in rows}

    def get_by_id(self, mapping_id: int) -> Optional[models.SupplierProduct]:
        return (
            self.db.query(models.SupplierProduct)
            .filter(models.SupplierProduct.id == mapping_id)
            .first()
        )

    def find_by_pair(self, supplier_id: int, product_id: int) -> Optional[models.SupplierProduct]:
        return (
            self.db.query(models.SupplierProduct)
            .filter(
                models.SupplierProduct.supplier_id == supplier_id,
                models.SupplierProduct.product_id == product_id,
            )
            .first()
        )

    def _clear_preferred(self, product_id: int, exclude_id: Optional[int] = None) -> None:
        # "Preferred" is scoped to the product (only one preferred supplier
        # per product), not to the supplier — unlike payment methods' default.
        #
        # Locks the product row first so two concurrent "make preferred"
        # requests for the same product serialize, and deliberately does NOT
        # commit: the clear and the caller's insert/update must land in one
        # transaction, otherwise a failure in between leaves the product with
        # no preferred supplier. uq_supplier_product_preferred (s66) is the
        # database-level backstop.
        from app.modules.products.models import Product

        # FOR NO KEY UPDATE: serializes these requests without blocking FK
        # checks (KEY SHARE) from e.g. PO item inserts, which could otherwise
        # form a lock cycle with PO creation holding the supplier.
        self.db.query(Product.id).filter(Product.id == product_id).with_for_update(key_share=True).first()
        query = self.db.query(models.SupplierProduct).filter(
            models.SupplierProduct.product_id == product_id,
            models.SupplierProduct.is_preferred.is_(True),
        )
        if exclude_id is not None:
            query = query.filter(models.SupplierProduct.id != exclude_id)
        query.update({"is_preferred": False}, synchronize_session=False)

    def _commit_mapping(self) -> None:
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            from fastapi import HTTPException, status
            from app.common.concurrency import integrity_error_detail, is_unique_violation

            if not is_unique_violation(exc):
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=integrity_error_detail(exc))

            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This product was changed by someone else at the same time "
                       "(duplicate supplier or preferred supplier). Refresh and try again.",
            )

    def create(self, supplier_id: int, data: schemas.SupplierProductCreate) -> models.SupplierProduct:
        if data.is_preferred:
            self._clear_preferred(data.product_id)
        db_mapping = models.SupplierProduct(supplier_id=supplier_id, **data.model_dump())
        self.db.add(db_mapping)
        self._commit_mapping()
        self.db.refresh(db_mapping)
        return self._stamp_display_fields([db_mapping])[0]

    def update(
        self, mapping_id: int, data: schemas.SupplierProductUpdate
    ) -> Optional[models.SupplierProduct]:
        db_mapping = self.get_by_id(mapping_id)
        if not db_mapping:
            return None
        update_data = data.model_dump(exclude_unset=True)
        if update_data.get("is_preferred"):
            self._clear_preferred(db_mapping.product_id, exclude_id=db_mapping.id)
        for field, value in update_data.items():
            setattr(db_mapping, field, value)
        self._commit_mapping()
        self.db.refresh(db_mapping)
        return self._stamp_display_fields([db_mapping])[0]

    def delete(self, mapping_id: int) -> bool:
        db_mapping = self.get_by_id(mapping_id)
        if db_mapping:
            self.db.delete(db_mapping)
            self.db.commit()
            return True
        return False


class PurchasingOrderRepository:
    def __init__(self, db: Session):
        self.db = db
    
    def get_next_po_number(self, branch_code: str = MAIN_SITE) -> str:
        """Generate next PO number: PO-BranchCode-YYXXXXXX with advisory lock"""
        year_yy = str(tz.year())[-2:]
        branch = branch_code or MAIN_SITE
        prefix = f"{doc_prefix('PO', branch)}-{year_yy}"
        return next_document_number(self.db, models.PurchasingOrder.purchasing_order_no, prefix)
    
    def create(
        self,
        order: schemas.PurchasingOrderCreate,
        initial_status: str = "pending",
        batch_id: Optional[str] = None,
        commit: bool = True,
    ) -> models.PurchasingOrder:
        order_data = order.model_dump(exclude={'items'})
        # Server-side sequential number generation with branch code
        branch_code = order_data.get('branch_code', MAIN_SITE)
        order_data['purchasing_order_no'] = self.get_next_po_number(branch_code)
        # Treat 0 as NULL for optional FK fields
        if not order_data.get('second_suppliers_id'):
            order_data['second_suppliers_id'] = None
        # Every PO is owed to the supplier: its payment term is the supplier's credit days.
        if order_data.get('credit_date') is None:
            order_data['credit_date'] = (
                self.db.query(models.Supplier.credit_days)
                .filter(models.Supplier.id == order_data.get('first_suppliers_id'))
                .scalar()
            ) or 0
        db_order = models.PurchasingOrder(
            **order_data,
            purchase_batch_id=batch_id,
            status=initial_status,
            created_date=tz.today(),
            added_date=tz.now()
        )
        self.db.add(db_order)
        self.db.flush()

        for item in order.items:
            db_item = models.PurchasingOrderItems(
                **item.model_dump(),
                tax_rate=self._line_tax_rate(item.material_id, None, order_data.get('first_suppliers_id')),
                purchasingorders_id=db_order.id,
                created_date=tz.today(),
                added_date=tz.now()
            )
            self.db.add(db_item)

        if commit:
            self.db.commit()
            self.db.refresh(db_order)
        else:
            self.db.flush()
        return db_order
    
    # Suppliers on these tax treatments charge no tax, whatever the product's rate.
    _UNTAXED_SUPPLIER_AREAS = ("domestic_zero_rated", "domestic_exempt", "export", "import")

    def _line_tax_rate(self, material_id, product_id, supplier_id):
        """Tax % for a PO line: the item's rate (the product's on an old product line),
        0 when the supplier's tax area is untaxed."""
        from decimal import Decimal
        from app.modules.materials.models import Material
        from app.modules.products.models import Product

        area = (
            self.db.query(models.Supplier.tax_area).filter(models.Supplier.id == supplier_id).scalar()
            if supplier_id else None
        )
        if area in self._UNTAXED_SUPPLIER_AREAS:
            return Decimal("0")
        if material_id:
            rate = self.db.query(Material.tax_rate).filter(Material.id == material_id).scalar()
        else:
            rate = self.db.query(Product.tax_rate).filter(Product.id == product_id).scalar()
        return Decimal(str(rate or 0))

    def get_by_id(self, order_id: int) -> Optional[models.PurchasingOrder]:
        return self.db.query(models.PurchasingOrder).filter(
            models.PurchasingOrder.id == order_id
        ).first()
    
    def get_by_id_with_items(self, order_id: int) -> Optional[models.PurchasingOrder]:
        """Get purchase order with items eagerly loaded to prevent N+1 queries"""
        return self.db.query(models.PurchasingOrder).options(
            joinedload(models.PurchasingOrder.items)
        ).filter(
            models.PurchasingOrder.id == order_id
        ).first()
    
    @staticmethod
    def _like(term: Optional[str]) -> Optional[str]:
        t = (term or "").strip()
        if not t:
            return None
        return "%" + t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"

    def _apply_filters(self, query, filters: schemas.PurchaseOrderListFilter):
        if filters.supplier_id:
            query = query.filter(
                or_(
                    models.PurchasingOrder.first_suppliers_id == filters.supplier_id,
                    models.PurchasingOrder.second_suppliers_id == filters.supplier_id
                )
            )
        if filters.branch_code:
            query = query.filter(models.PurchasingOrder.branch_code == filters.branch_code)
        # Branch-based access control: filter by allowed branches
        elif filters.branch_codes:
            query = query.filter(models.PurchasingOrder.branch_code.in_(filters.branch_codes))
        if filters.date_from:
            query = query.filter(models.PurchasingOrder.purchasing_order_date >= filters.date_from)
        if filters.date_to:
            query = query.filter(models.PurchasingOrder.purchasing_order_date <= filters.date_to)
        if filters.batch_id:
            query = query.filter(models.PurchasingOrder.purchase_batch_id == filters.batch_id)
        if filters.added_from:
            query = query.filter(models.PurchasingOrder.added_date >= filters.added_from)
        if filters.added_to:
            from datetime import timedelta
            query = query.filter(models.PurchasingOrder.added_date < filters.added_to + timedelta(days=1))
        rpat = self._like(filters.requested_by)
        if rpat:
            from app.auth.models import User
            query = query.filter(models.PurchasingOrder.created_by.in_(
                self.db.query(User.id).filter(or_(
                    User.username.ilike(rpat, escape="\\"),
                    User.first_name.ilike(rpat, escape="\\"),
                    User.last_name.ilike(rpat, escape="\\"),
                ))
            ))
        pat = self._like(filters.search)
        if pat:
            query = query.filter(or_(
                models.PurchasingOrder.purchasing_order_no.ilike(pat, escape="\\"),
                models.PurchasingOrder.first_suppliers_id.in_(
                    self.db.query(models.Supplier.id).filter(models.Supplier.company_name.ilike(pat, escape="\\"))
                ),
            ))
        if filters.for_grn:
            # Only return POs that are eligible for GRN creation (not yet fully received)
            query = query.filter(
                models.PurchasingOrder.status.in_(["approved", "partially_completed"])
            )
        elif filters.status:
            query = query.filter(models.PurchasingOrder.status == filters.status)
        return query

    def get_all(self, filters: schemas.PurchaseOrderListFilter) -> List[models.PurchasingOrder]:
        query = self.db.query(models.PurchasingOrder).options(
            joinedload(models.PurchasingOrder.first_supplier),
            joinedload(models.PurchasingOrder.second_supplier),
            joinedload(models.PurchasingOrder.items),
        )
        query = self._apply_filters(query, filters)
        # id as tiebreaker: orders of the same date otherwise come back in arbitrary order
        return query.order_by(models.PurchasingOrder.purchasing_order_date.desc(), models.PurchasingOrder.id.desc()).offset(filters.skip).limit(filters.limit).all()

    _PO_SORTS = {
        "purchasing_order_no": models.PurchasingOrder.purchasing_order_no,
        "purchasing_order_date": models.PurchasingOrder.purchasing_order_date,
        "good_received_note_date": models.PurchasingOrder.good_received_note_date,
        "branch_code": models.PurchasingOrder.branch_code,
        "status": models.PurchasingOrder.status,
        "payment_method": models.PurchasingOrder.payment_method,
        "added_date": models.PurchasingOrder.added_date,
    }

    def get_page(self, filters: schemas.PurchaseOrderListFilter, page: int, size: int, sort_by: Optional[str] = None, order: str = "desc"):
        from sqlalchemy import func
        from sqlalchemy.orm import selectinload

        base = self._apply_filters(self.db.query(models.PurchasingOrder), filters)
        total = base.with_entities(func.count(models.PurchasingOrder.id)).scalar() or 0
        query = base.options(
            joinedload(models.PurchasingOrder.first_supplier),
            joinedload(models.PurchasingOrder.second_supplier),
            selectinload(models.PurchasingOrder.items).selectinload(models.PurchasingOrderItems.material),
        )
        if sort_by in ("supplier_display_name", "supplier_name"):
            query = query.outerjoin(models.Supplier, models.PurchasingOrder.first_suppliers_id == models.Supplier.id)
            col = func.lower(models.Supplier.company_name)
        else:
            col = self._PO_SORTS.get(sort_by or "purchasing_order_date") or models.PurchasingOrder.purchasing_order_date
        col = col.desc() if order == "desc" else col.asc()
        rows = query.order_by(col, models.PurchasingOrder.id.desc()).offset(page * size).limit(size).all()
        return rows, total

    def update(self, order_id: int, order_update: schemas.PurchasingOrderUpdate) -> Optional[models.PurchasingOrder]:
        db_order = self.get_by_id(order_id)
        if db_order:
            update_data = order_update.model_dump(exclude_unset=True)
            
            # Treat 0 as NULL for optional FK fields
            if 'second_suppliers_id' in update_data and not update_data['second_suppliers_id']:
                update_data['second_suppliers_id'] = None
            
            items_data = update_data.pop('items', None)
            
            for field, value in update_data.items():
                setattr(db_order, field, value)
            
            if items_data is not None:
                self.db.query(models.PurchasingOrderItems).filter(
                    models.PurchasingOrderItems.purchasingorders_id == order_id
                ).delete()

                for item in items_data:
                    item = {k: v for k, v in item.items() if k != "tax_rate"}
                    item.setdefault("warrenty_month", "0")
                    db_item = models.PurchasingOrderItems(
                        **item,
                        tax_rate=self._line_tax_rate(item.get("material_id"), item.get("product_id"), db_order.first_suppliers_id),
                        purchasingorders_id=db_order.id,
                        created_date=tz.today(),
                        added_date=tz.now()
                    )
                    self.db.add(db_item)
            
            self.db.commit()
            self.db.refresh(db_order)
        return db_order
    
    def delete(self, order_id: int) -> bool:
        db_order = self.get_by_id(order_id)
        if db_order:
            # Cannot delete if GRN is created or supplier payments are made
            if db_order.good_received_notes:
                raise ValueError("Cannot delete purchase order because Goods Received Note (GRN) has already been created.")
            
            if db_order.payments:
                raise ValueError("Cannot delete purchase order because Supplier Payments have already been made.")
            
            # Get PO item IDs for cascading
            po_item_ids = [
                item_id for (item_id,) in
                self.db.query(models.PurchasingOrderItems.id).filter(
                    models.PurchasingOrderItems.purchasingorders_id == order_id
                ).all()
            ]
            
            # Cascade-delete GRN items linked to this PO's items
            if po_item_ids:
                self.db.query(models.GoodReceivedItems).filter(
                    models.GoodReceivedItems.purchasing_order_items_id.in_(po_item_ids)
                ).delete(synchronize_session=False)
            
            # Delete GRNs linked to this PO
            self.db.query(models.GoodReceivedNote).filter(
                models.GoodReceivedNote.purchasingorders_id == order_id
            ).delete()
            
            # Delete PO items
            self.db.query(models.PurchasingOrderItems).filter(
                models.PurchasingOrderItems.purchasingorders_id == order_id
            ).delete()
            self.db.delete(db_order)
            self.db.commit()
            return True
        return False
    
    def count_daily_orders_by_branch(self, branch_code: str, target_date: date) -> int:
        return self.db.query(models.PurchasingOrder).filter(
            and_(
                models.PurchasingOrder.branch_code == branch_code,
                func.date(models.PurchasingOrder.added_date) == target_date,
                # a cancelled PO (typo, duplicate) does not use up the day's allowance
                models.PurchasingOrder.status != "cancelled",
            )
        ).count()

class PurchasingReturnRepository:
    def __init__(self, db: Session):
        self.db = db
    
    def get_next_return_number(self, branch_code: str = None) -> str:
        """Generate next Purchase Return number: PRN-BranchCode-YYXXXXXX with advisory lock"""
        year_yy = str(tz.year())[-2:]
        
        # Extract branch code with default
        branch_code = branch_code or MAIN_SITE
        
        prefix = f"{doc_prefix('PRN', branch_code)}-{year_yy}"
        self.db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:prefix))"), {"prefix": prefix})
        last = (
            self.db.query(models.PurchasingReturn)
            .filter(models.PurchasingReturn.purchasing_return_no.like(f"{prefix}%"))
            .order_by(models.PurchasingReturn.id.desc())
            .first()
        )
        if last:
            try:
                last_part = last.purchasing_return_no.split("-")[-1]
                last_seq = int(last_part[2:])
                next_seq = last_seq + 1
            except (ValueError, IndexError):
                next_seq = 1
        else:
            next_seq = 1
        return f"{prefix}{next_seq:06d}"
    
    def create(self, return_data: schemas.PurchasingReturnCreate) -> models.PurchasingReturn:
        return_dict = return_data.model_dump(exclude={'items'})
        # Server-side sequential number generation
        branch_code = return_data.branch_code or MAIN_SITE
        return_dict['purchasing_return_no'] = self.get_next_return_number(branch_code)
        db_return = models.PurchasingReturn(**return_dict, added_date=tz.today())
        self.db.add(db_return)
        self.db.flush()
        
        for item in return_data.items:
            db_item = models.PurchasingReturnItems(
                **item.model_dump(),
                purchasingreturn_id=db_return.id,
                branch_code=return_dict['branch_code'],
                added_date=tz.now()
            )
            self.db.add(db_item)
        
        self.db.commit()
        self.db.refresh(db_return)
        return db_return
    
    def get_by_id(self, return_id: int) -> Optional[models.PurchasingReturn]:
        return self.db.query(models.PurchasingReturn).options(
            joinedload(models.PurchasingReturn.items).joinedload(models.PurchasingReturnItems.product)
        ).filter(
            models.PurchasingReturn.id == return_id
        ).first()
    
    def get_all(self, skip: int = 0, limit: int = 100) -> List[models.PurchasingReturn]:
        return self.db.query(models.PurchasingReturn).order_by(
            models.PurchasingReturn.added_date.desc()
        ).offset(skip).limit(limit).all()


class GoodReceivedNoteRepository:
    def __init__(self, db: Session):
        self.db = db
    
    def get_next_grn_number(self, branch_code: str = MAIN_SITE) -> str:
        """Generate next GRN number: GRN-BranchCode-YYXXXXXX with advisory lock"""
        year_yy = str(tz.year())[-2:]
        branch = branch_code or MAIN_SITE
        prefix = f"{doc_prefix('GRN', branch)}-{year_yy}"
        self.db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:prefix))"), {"prefix": prefix})
        last = (
            self.db.query(models.GoodReceivedNote)
            .filter(models.GoodReceivedNote.good_received_no.like(f"{prefix}%"))
            .order_by(models.GoodReceivedNote.id.desc())
            .first()
        )
        if last:
            try:
                last_part = last.good_received_no.split("-")[-1]
                last_seq = int(last_part[2:])
                next_seq = last_seq + 1
            except (ValueError, IndexError):
                next_seq = 1
        else:
            next_seq = 1
        return f"{prefix}{next_seq:06d}"
    
    def create(self, grn: schemas.GoodReceivedNoteCreate) -> models.GoodReceivedNote:
        grn_data = grn.model_dump()
        if not grn_data.get('supplier_invoice_date'):
            grn_data['supplier_invoice_date'] = grn_data['good_received_date']
        # Server-side sequential number generation with branch code
        branch_code = grn_data.get('branch_code', MAIN_SITE)
        grn_data['good_received_no'] = self.get_next_grn_number(branch_code)
        db_grn = models.GoodReceivedNote(
            **grn_data,
            created_date=tz.today(),
            added_date=tz.now()
        )
        self.db.add(db_grn)
        self.db.flush()
        self.db.refresh(db_grn)
        return db_grn
    
    def get_by_id(self, grn_id: int) -> Optional[models.GoodReceivedNote]:
        return self.db.query(models.GoodReceivedNote).filter(models.GoodReceivedNote.id == grn_id).first()
    
    def get_all(self, filters: schemas.GoodReceivedNoteListFilter) -> List[models.GoodReceivedNote]:
        query = self.db.query(models.GoodReceivedNote).options(
            joinedload(models.GoodReceivedNote.purchasing_order),
            joinedload(models.GoodReceivedNote.location),
        )
        
        if filters.branch_code:
            query = query.filter(models.GoodReceivedNote.branch_code == filters.branch_code)
        elif filters.branch_codes:
            # Multi-branch filtering for branch-based access control
            query = query.filter(models.GoodReceivedNote.branch_code.in_(filters.branch_codes))
        if filters.date_from:
            query = query.filter(models.GoodReceivedNote.good_received_date >= filters.date_from)
        if filters.date_to:
            query = query.filter(models.GoodReceivedNote.good_received_date <= filters.date_to)
        
        return query.order_by(models.GoodReceivedNote.added_date.desc()).offset(filters.skip).limit(filters.limit).all()
    
    def update(self, grn_id: int, grn: schemas.GoodReceivedNoteCreate) -> Optional[models.GoodReceivedNote]:
        db_grn = self.get_by_id(grn_id)
        if db_grn:
            update_data = grn.model_dump()
            for field, value in update_data.items():
                setattr(db_grn, field, value)
            self.db.commit()
            self.db.refresh(db_grn)
        return db_grn
    
    def get_items(self, grn_id: int) -> List[models.GoodReceivedItems]:
        grn = self.get_by_id(grn_id)
        if not grn:
            return []
        return self.db.query(models.GoodReceivedItems).filter(
            models.GoodReceivedItems.good_received_note == grn.good_received_no
        ).all()
    
    def create_item(self, item: schemas.GoodReceivedItemCreate) -> models.GoodReceivedItems:
        db_item = models.GoodReceivedItems(
            **item.model_dump(),
            created_date=tz.today(),
            added_date=tz.now()
        )
        self.db.add(db_item)
        self.db.commit()
        self.db.refresh(db_item)
        return db_item


class SupplierCreditsSettleRepository:
    def __init__(self, db: Session):
        self.db = db
    
    def create(self, settle: schemas.SupplierCreditsSettleCreate) -> models.SupplierCreditsSettle:
        settle_data = settle.model_dump(exclude={"transactions"})
        db_settle = models.SupplierCreditsSettle(
            **settle_data,
            created_date=tz.now()
        )
        self.db.add(db_settle)
        self.db.flush()

        for transaction in settle.transactions:
            db_transaction = models.SupplierCreditsSettleTransaction(
                **transaction.model_dump(),
                supplier_credit_settle_id=db_settle.id,
                created_date=tz.now()
            )
            self.db.add(db_transaction)
        
        self.db.commit()
        self.db.refresh(db_settle)
        return db_settle
    
    def get_by_id(self, settle_id: int) -> Optional[models.SupplierCreditsSettle]:
        return self.db.query(models.SupplierCreditsSettle).filter(
            models.SupplierCreditsSettle.id == settle_id
        ).first()
    
    def get_all(
        self, skip: int = 0, limit: int = 100, branch_codes: Optional[List[str]] = None
    ) -> List[models.SupplierCreditsSettle]:
        q = self.db.query(models.SupplierCreditsSettle)
        if branch_codes is not None:
            q = q.filter(models.SupplierCreditsSettle.branch_code.in_(branch_codes))
        return q.order_by(
            models.SupplierCreditsSettle.created_date.desc()
        ).offset(skip).limit(limit).all()
    
    def get_by_supplier(self, supplier_id: int) -> List[models.SupplierCreditsSettle]:
        return self.db.query(models.SupplierCreditsSettle).filter(
            models.SupplierCreditsSettle.suppliers_id == supplier_id
        ).order_by(models.SupplierCreditsSettle.created_date.desc()).all()
    
    def get_transactions(self, settle_id: int) -> List[models.SupplierCreditsSettleTransaction]:
        return self.db.query(models.SupplierCreditsSettleTransaction).filter(
            models.SupplierCreditsSettleTransaction.supplier_credit_settle_id == settle_id
        ).all()
    
    def delete(self, settle_id: int) -> bool:
        db_settle = self.get_by_id(settle_id)
        if db_settle:
            self.db.query(models.SupplierCreditsSettleTransaction).filter(
                models.SupplierCreditsSettleTransaction.supplier_credit_settle_id == settle_id
            ).delete()
            self.db.delete(db_settle)
            self.db.commit()
            return True
        return False


class SupplierPaymentRepository:
    
    def __init__(self, db: Session):
        self.db = db
    
    def _generate_payment_no(self) -> str:
        year = tz.year()
        prefix = f"SP-{year}"
        
        # Advisory lock to prevent race conditions on sequence generation
        self.db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:prefix))"), {"prefix": prefix})
        last_payment = self.db.query(models.SupplierPayment).filter(
            models.SupplierPayment.payment_no.like(f"{prefix}-%")
        ).order_by(models.SupplierPayment.id.desc()).first()
        
        if last_payment:
            try:
                last_num = int(last_payment.payment_no.split("-")[-1])
                new_num = last_num + 1
            except (ValueError, IndexError):
                new_num = 1
        else:
            new_num = 1
        
        return f"{prefix}-{new_num:05d}"
    
    def create(self, payment: schemas.SupplierPaymentCreate, created_by: int = None) -> models.SupplierPayment:
        # Retry loop to handle concurrent payment number collisions
        for attempt in range(5):
            payment_no = self._generate_payment_no()
            
            db_payment = models.SupplierPayment(
                payment_no=payment_no,
                supplier_id=payment.supplier_id,
                purchasing_order_id=payment.purchasing_order_id,
                payment_date=payment.payment_date,
                payment_method=payment.payment_method,
                payment_amount=payment.payment_amount,
                reference_number=payment.reference_number,
                bank_name=payment.bank_name,
                branch_code=payment.branch_code,
                payment_for=payment.payment_for,
                invoice_reference=payment.invoice_reference,
                remarks=payment.remarks,
                status="pending",
                created_date=tz.now(),
                created_by=created_by
            )
            self.db.add(db_payment)
            try:
                self.db.commit()
                self.db.refresh(db_payment)
                return db_payment
            except IntegrityError:
                self.db.rollback()
                continue
        
        raise ValueError("Failed to generate unique payment number after 5 attempts. Please retry.")
    
    def get_by_id(self, payment_id: int) -> Optional[models.SupplierPayment]:
        return self.db.query(models.SupplierPayment).filter(
            models.SupplierPayment.id == payment_id
        ).first()
    
    def get_all(self, filters: schemas.SupplierPaymentListFilter) -> List[models.SupplierPayment]:
        query = self.db.query(models.SupplierPayment).options(
            joinedload(models.SupplierPayment.supplier),
            joinedload(models.SupplierPayment.purchasing_order),
        )
        
        if filters.supplier_id:
            query = query.filter(models.SupplierPayment.supplier_id == filters.supplier_id)
        if filters.branch_code:
            query = query.filter(models.SupplierPayment.branch_code == filters.branch_code)
        elif filters.branch_codes is not None:
            query = query.filter(models.SupplierPayment.branch_code.in_(filters.branch_codes))
        if filters.payment_method:
            query = query.filter(models.SupplierPayment.payment_method == filters.payment_method)
        if filters.payment_for:
            query = query.filter(models.SupplierPayment.payment_for == filters.payment_for)
        if filters.status:
            query = query.filter(models.SupplierPayment.status == filters.status)
        if filters.date_from:
            query = query.filter(models.SupplierPayment.payment_date >= filters.date_from)
        if filters.date_to:
            query = query.filter(models.SupplierPayment.payment_date <= filters.date_to)
        
        return query.order_by(
            models.SupplierPayment.payment_date.desc(),
            models.SupplierPayment.created_date.desc()
        ).offset(filters.skip).limit(filters.limit).all()
    
    def get_by_supplier(self, supplier_id: int, skip: int = 0, limit: int = 100) -> List[models.SupplierPayment]:
        return self.db.query(models.SupplierPayment).filter(
            models.SupplierPayment.supplier_id == supplier_id
        ).order_by(
            models.SupplierPayment.payment_date.desc()
        ).offset(skip).limit(limit).all()
    
    def update(self, payment_id: int, payment_update: schemas.SupplierPaymentUpdate) -> Optional[models.SupplierPayment]:
        db_payment = self.get_by_id(payment_id)
        if db_payment:
            update_data = payment_update.model_dump(exclude_unset=True)
            for field, value in update_data.items():
                setattr(db_payment, field, value)
            self.db.commit()
            self.db.refresh(db_payment)
        return db_payment
    
    def verify(self, payment_id: int, verified_by: int) -> Optional[models.SupplierPayment]:
        # Lock the payment row to prevent concurrent verify/cancel
        db_payment = self.db.query(models.SupplierPayment).filter(
            models.SupplierPayment.id == payment_id
        ).with_for_update().first()
        if db_payment and db_payment.status == "pending":
            db_payment.status = "verified"
            db_payment.verified_by = verified_by
            db_payment.verified_date = tz.now()
            self.db.commit()
            self.db.refresh(db_payment)
        return db_payment
    
    def cancel(self, payment_id: int, remarks: Optional[str] = None) -> Optional[models.SupplierPayment]:
        # Lock the payment row to prevent concurrent verify/cancel
        db_payment = self.db.query(models.SupplierPayment).filter(
            models.SupplierPayment.id == payment_id
        ).with_for_update().first()
        if db_payment and db_payment.status == "pending":
            if remarks is not None:
                db_payment.remarks = remarks
            db_payment.status = "cancelled"
            self.db.commit()
            self.db.refresh(db_payment)
        return db_payment
    
    def delete(self, payment_id: int) -> bool:
        db_payment = self.get_by_id(payment_id)
        if db_payment and db_payment.status == "pending":
            self.db.delete(db_payment)
            self.db.commit()
            return True
        return False
    
    def get_total_by_supplier(self, supplier_id: int, status: str = "verified") -> float:
        result = self.db.query(func.sum(models.SupplierPayment.payment_amount)).filter(
            models.SupplierPayment.supplier_id == supplier_id,
            models.SupplierPayment.status == status
        ).scalar()
        return float(result) if result else 0.0


class SupplierAdvancePaymentRepository:
    """Repository for Supplier Advance Payments"""
    
    def __init__(self, db: Session):
        self.db = db
    
    def _generate_advance_no(self) -> str:
        """Generate unique advance payment number: ADV-YYYY-XXXXX with advisory lock"""
        year = tz.year()
        prefix = f"ADV-{year}"
        
        # Advisory lock to prevent race conditions on sequence generation
        self.db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:prefix))"), {"prefix": prefix})
        last_advance = self.db.query(models.SupplierAdvancePayment).filter(
            models.SupplierAdvancePayment.advance_no.like(f"{prefix}-%")
        ).order_by(models.SupplierAdvancePayment.id.desc()).first()
        
        if last_advance:
            try:
                last_num = int(last_advance.advance_no.split("-")[-1])
                new_num = last_num + 1
            except (ValueError, IndexError):
                new_num = 1
        else:
            new_num = 1
        
        return f"{prefix}-{new_num:05d}"
    
    def create(self, data: schemas.SupplierAdvancePaymentCreate, created_by: Optional[int] = None) -> models.SupplierAdvancePayment:
        # Retry loop to handle concurrent advance number collisions
        for attempt in range(5):
            advance_no = self._generate_advance_no()
            
            db_advance = models.SupplierAdvancePayment(
                advance_no=advance_no,
                supplier_id=data.supplier_id,
                purchasing_order_id=data.purchasing_order_id,
                payment_date=data.payment_date,
                branch_code=data.branch_code,
                payment_method=data.payment_method,
                original_amount=data.original_amount,
                applied_amount=0,
                remaining_amount=data.original_amount,  # Initially, remaining = original
                reference_number=data.reference_number,
                bank_name=data.bank_name,
                is_fully_applied=False,
                remarks=data.remarks,
                created_by=created_by
            )
            self.db.add(db_advance)
            try:
                self.db.commit()
                self.db.refresh(db_advance)
                return db_advance
            except IntegrityError:
                self.db.rollback()
                continue
        
        raise ValueError("Failed to generate unique advance number after 5 attempts. Please retry.")
    
    def get_by_id(self, advance_id: int) -> Optional[models.SupplierAdvancePayment]:
        return self.db.query(models.SupplierAdvancePayment).options(
            joinedload(models.SupplierAdvancePayment.applications),
            joinedload(models.SupplierAdvancePayment.purchasing_order),
        ).filter(models.SupplierAdvancePayment.id == advance_id).first()
    
    def get_by_advance_no(self, advance_no: str) -> Optional[models.SupplierAdvancePayment]:
        return self.db.query(models.SupplierAdvancePayment).filter(
            models.SupplierAdvancePayment.advance_no == advance_no
        ).first()
    
    def get_all(self, filters: schemas.SupplierAdvancePaymentListFilter) -> List[models.SupplierAdvancePayment]:
        query = self.db.query(models.SupplierAdvancePayment).options(
            joinedload(models.SupplierAdvancePayment.supplier),
            joinedload(models.SupplierAdvancePayment.purchasing_order),
        )
        
        if filters.supplier_id:
            query = query.filter(models.SupplierAdvancePayment.supplier_id == filters.supplier_id)
        if filters.branch_code:
            query = query.filter(models.SupplierAdvancePayment.branch_code == filters.branch_code)
        elif filters.branch_codes is not None:
            query = query.filter(models.SupplierAdvancePayment.branch_code.in_(filters.branch_codes))
        if filters.is_fully_applied is not None:
            query = query.filter(models.SupplierAdvancePayment.is_fully_applied == filters.is_fully_applied)
        if filters.date_from:
            query = query.filter(models.SupplierAdvancePayment.payment_date >= filters.date_from)
        if filters.date_to:
            query = query.filter(models.SupplierAdvancePayment.payment_date <= filters.date_to)
        
        return query.order_by(models.SupplierAdvancePayment.created_at.desc()
        ).offset(filters.skip).limit(filters.limit).all()
    
    def get_active_by_supplier(self, supplier_id: int) -> List[models.SupplierAdvancePayment]:
        """Get all active advance payments with available balance for a supplier"""
        return self.db.query(models.SupplierAdvancePayment).filter(
            models.SupplierAdvancePayment.supplier_id == supplier_id,
            models.SupplierAdvancePayment.is_fully_applied == False,
            models.SupplierAdvancePayment.remaining_amount > 0
        ).order_by(models.SupplierAdvancePayment.payment_date).all()
    
    def get_balance_by_supplier(self, supplier_id: int) -> float:
        """Get total available advance balance for a supplier"""
        result = self.db.query(func.sum(models.SupplierAdvancePayment.remaining_amount)).filter(
            models.SupplierAdvancePayment.supplier_id == supplier_id,
            models.SupplierAdvancePayment.is_fully_applied == False
        ).scalar()
        return float(result) if result else 0.0
    
    def update(self, advance_id: int, data: schemas.SupplierAdvancePaymentUpdate) -> Optional[models.SupplierAdvancePayment]:
        db_advance = self.db.query(models.SupplierAdvancePayment).filter(
            models.SupplierAdvancePayment.id == advance_id
        ).first()
        
        if db_advance and not db_advance.is_fully_applied:
            update_data = data.model_dump(exclude_unset=True)
            for field, value in update_data.items():
                setattr(db_advance, field, value)
            self.db.commit()
            self.db.refresh(db_advance)
        return db_advance
    
    def apply_to_grn(self, advance_id: int, application_amount, commit: bool = True) -> Optional[models.SupplierAdvancePayment]:
        """Apply advance to GRN - reduce remaining balance (row-locked to prevent race conditions).

        ``commit=False`` leaves the change in the caller's transaction, so the
        balance and the application row are saved together or not at all."""
        # SELECT FOR UPDATE to prevent concurrent applications from overwriting each other
        # populate_existing: the row may already be in this session's identity map (the caller loaded it to
        # pre-check the balance); without it the lock is taken but the stale balance is what gets re-validated.
        db_advance = self.db.query(models.SupplierAdvancePayment).filter(
            models.SupplierAdvancePayment.id == advance_id
        ).with_for_update().populate_existing().first()
        
        if db_advance:
            amount = Decimal(str(application_amount))
            new_applied = Decimal(str(db_advance.applied_amount or 0)) + amount
            # What the supplier already paid back is gone: it can't be applied to goods as well.
            new_remaining = Decimal(str(db_advance.original_amount or 0)) - Decimal(str(db_advance.returned_amount or 0)) - new_applied
            
            # Re-validate balance under lock to prevent over-application
            if new_remaining < 0:
                raise ValueError(
                    f"Insufficient advance balance. Available: {db_advance.remaining_amount}, Requested: {amount}"
                )
            
            db_advance.applied_amount = new_applied
            db_advance.remaining_amount = new_remaining
            
            # Update status if fully applied
            if db_advance.remaining_amount <= 0:
                db_advance.is_fully_applied = True
                db_advance.remaining_amount = Decimal("0")
            
            if commit:
                self.db.commit()
                self.db.refresh(db_advance)
            else:
                self.db.flush()
        return db_advance
    
    def delete(self, advance_id: int) -> bool:
        """Delete an advance payment (only if no applications)"""
        db_advance = self.db.query(models.SupplierAdvancePayment).filter(
            models.SupplierAdvancePayment.id == advance_id
        ).first()
        
        if db_advance and float(db_advance.applied_amount) == 0:
            self.db.delete(db_advance)
            self.db.commit()
            return True
        return False


class SupplierAdvanceApplicationRepository:
    """Repository for Supplier Advance Applications"""
    
    def __init__(self, db: Session):
        self.db = db
    
    def create(self, data: schemas.SupplierAdvanceApplicationCreate, created_by: Optional[int] = None) -> models.SupplierAdvanceApplication:
        db_application = models.SupplierAdvanceApplication(
            advance_id=data.advance_id,
            grn_id=data.grn_id,
            applied_amount=data.applied_amount,
            application_date=data.application_date,
            remarks=data.remarks
        )
        self.db.add(db_application)
        self.db.commit()
        self.db.refresh(db_application)
        return db_application
    
    def get_by_id(self, application_id: int) -> Optional[models.SupplierAdvanceApplication]:
        return self.db.query(models.SupplierAdvanceApplication).filter(
            models.SupplierAdvanceApplication.id == application_id
        ).first()
    
    def get_by_advance(self, advance_id: int) -> List[models.SupplierAdvanceApplication]:
        return self.db.query(models.SupplierAdvanceApplication).filter(
            models.SupplierAdvanceApplication.advance_id == advance_id
        ).order_by(models.SupplierAdvanceApplication.application_date).all()
    
    def get_by_grn(self, grn_id: int) -> List[models.SupplierAdvanceApplication]:
        return self.db.query(models.SupplierAdvanceApplication).filter(
            models.SupplierAdvanceApplication.grn_id == grn_id
        ).all()
    
    def get_total_by_grn(self, grn_id: int) -> float:
        """Get total advance applications applied to a GRN"""
        result = self.db.query(func.sum(models.SupplierAdvanceApplication.applied_amount)).filter(
            models.SupplierAdvanceApplication.grn_id == grn_id
        ).scalar()
        return float(result) if result else 0.0

