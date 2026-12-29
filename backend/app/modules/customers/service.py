from typing import List, Optional
from sqlalchemy.orm import Session, joinedload, selectinload
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from app.common.concurrency import ensure_not_stale, integrity_error_detail, is_unique_violation
from fastapi import HTTPException, status
from datetime import datetime, date
from decimal import Decimal
from app.core import timezone as tz
from app.common.audit import log_audit, diff_changes
from app.modules.customers import repository, schemas
from app.modules.customers.models import Customer, CustomerContactPerson, CustomerCuponCodes, CouponUsage, CustomerGiftVoucher, VoucherUsage
from app.modules.products.models import Product

class CustomerService:
    def _attach_user_names(self, db: Session, customers: List[Customer]) -> None:
        """Resolve created_by/updated_by ids to display names, in one batched
        query, and stamp them onto each customer as dynamic attributes."""
        from app.auth.models import User

        user_ids = {
            uid for c in customers for uid in (c.created_by, c.updated_by) if uid
        }
        if not user_ids:
            for c in customers:
                c.created_by_name = None
                c.updated_by_name = None
            return

        users = db.query(User).filter(User.id.in_(user_ids)).all()
        name_map = {
            u.id: (f"{u.first_name or ''} {u.last_name or ''}".strip() or u.username)
            for u in users
        }
        for c in customers:
            c.created_by_name = name_map.get(c.created_by)
            c.updated_by_name = name_map.get(c.updated_by)

    def get_customer(self, db: Session, customer_id: int) -> Customer:
        customer = repository.customer_repository.get_by_id(db, customer_id)
        if not customer:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Customer with id {customer_id} not found"
            )
        self._attach_user_names(db, [customer])
        return customer

    def get_all_customers(self, db: Session, skip: int = 0, limit: int = 100, active_only: bool = False, customer_type: Optional[str] = None) -> List[Customer]:
        customers = repository.customer_repository.get_all(db, skip, limit, active_only, customer_type)
        self._attach_user_names(db, customers)
        return customers

    def search_customers(self, db: Session, query: str, skip: int = 0, limit: int = 100, customer_type: Optional[str] = None) -> List[Customer]:
        customers = repository.customer_repository.search(db, query, skip, limit, customer_type)
        self._attach_user_names(db, customers)
        return customers

    # Identifiers that single out one customer (case / surrounding spaces ignored,
    # blanks not compared). Names and mobile numbers are intentionally NOT unique.
    UNIQUE_FIELDS = {
        "email": ("Email", "uq_customers_email_ci"),
        "id_card_number": ("ID card number", "uq_customers_id_card_ci"),
        "passport_no": ("Passport number", "uq_customers_passport_ci"),
        "company_registration_number": ("Company registration number", "uq_customers_company_reg_ci"),
        "tax_registration_number": ("Tax registration number", "uq_customers_tax_reg_ci"),
    }

    def _check_unique(self, db: Session, values: dict, exclude_id: Optional[int] = None) -> None:
        for field, (label, _idx) in self.UNIQUE_FIELDS.items():
            value = (values.get(field) or "").strip()
            if not value:
                continue
            q = db.query(Customer.id).filter(func.lower(func.btrim(getattr(Customer, field))) == value.lower())
            if exclude_id is not None:
                q = q.filter(Customer.id != exclude_id)
            if q.first():
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"{label} '{value}' is already used by another customer.",
                )

    def _check_references(self, db: Session, values: dict) -> None:
        """Country ids must exist; currency must be a configured active currency."""
        from app.modules.common.models import Country
        from app.modules.settings.models import Currency

        for field in ("country_id", "billing_country_id", "shipping_country_id"):
            cid = values.get(field)
            if cid and not db.query(Country.id).filter(Country.id == cid).first():
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown country ({field}={cid})")
        code = values.get("default_currency")
        if code and not db.query(Currency.id).filter(Currency.code == code, Currency.is_active.is_(True)).first():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Currency '{code}' is not a configured, active currency.")

    @staticmethod
    def _rules_for_type(values: dict) -> None:
        """The same required-field rules as creation, applied to the merged record."""
        if str(getattr(values.get("customer_type"), "value", values.get("customer_type")) or "individual") == "business":
            if not (values.get("company_name") or "").strip():
                raise HTTPException(status_code=422, detail="company_name is required for business customers")
            if not (values.get("mobile_contact_number") or "").strip():
                raise HTTPException(status_code=422, detail="mobile_contact_number is required for business customers")
        else:
            missing = [f for f in schemas._INDIVIDUAL_REQUIRED if not (values.get(f) or "").strip()]
            if missing:
                raise HTTPException(status_code=422, detail=f"Required for individual customers: {', '.join(missing)}")

    def _unique_violation(self, exc: IntegrityError) -> HTTPException:
        raw = str(getattr(exc, "orig", exc))
        for _f, (label, idx) in self.UNIQUE_FIELDS.items():
            if idx in raw:
                return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"{label} is already used by another customer.")
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=integrity_error_detail(exc))

    def create_customer(self, db: Session, customer: schemas.CustomerCreate, user_id: int) -> Customer:
        values = customer.model_dump()
        self._check_references(db, values)
        self._check_unique(db, values)
        try:
            created = repository.customer_repository.create(db, customer, user_id)
            log_audit(
                db,
                user_id=user_id or 0,
                action="create",
                entity_type="customer",
                entity_id=created.id,
                changes={"customer_name": created.customer_name},
            )
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise self._unique_violation(exc)
        self._attach_user_names(db, [created])
        return created

    def update_customer(self, db: Session, customer_id: int, customer: schemas.CustomerUpdate, user_id: int) -> Customer:
        submitted_fields = customer.model_dump(exclude_unset=True, exclude={"expected_version"})

        # Row lock first: the stale check, the rules and the write must not interleave with another save.
        before = db.query(Customer).filter(Customer.id == customer_id).with_for_update().first()
        if not before:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Customer with id {customer_id} not found"
            )
        ensure_not_stale(before.updated_at, None, f"Customer '{before.customer_name}'", customer.expected_version)

        merged = {c.name: getattr(before, c.name) for c in Customer.__table__.columns}
        merged.update(submitted_fields)
        self._check_references(db, submitted_fields)
        if "customer_type" in submitted_fields:
            new_type = str(getattr(submitted_fields["customer_type"], "value", submitted_fields["customer_type"]) or "")
            if new_type != "business" and before.customer_type == "business" and db.query(CustomerContactPerson.id).filter(
                CustomerContactPerson.customer_id == customer_id
            ).first():
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Remove the contact persons first: only business customers can have contact persons.",
                )
        if {"mobile_contact_number", "home_contact_number"} & set(submitted_fields):
            # Compare against the stored value of the field that was not sent.
            from app.common.validators import normalize_phone_number

            def _norm(value):
                try:
                    return normalize_phone_number(value)
                except ValueError:  # legacy value in an old format: compare as typed
                    return str(value).strip() or None

            first = _norm(merged.get("mobile_contact_number"))
            second = _norm(merged.get("home_contact_number"))
            if first and second and first == second:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Contact No 1 and Contact No 2 must be different",
                )
        if set(submitted_fields) & ({"customer_type", "company_name", "mobile_contact_number"} | set(schemas._INDIVIDUAL_REQUIRED)):
            # (legacy rows missing unrelated person fields can still be edited)
            self._rules_for_type(merged)
        self._check_unique(db, submitted_fields, exclude_id=customer_id)
        # SAL-28: a customer who still owes money (or has orders waiting on credit) stays active until settled
        if submitted_fields.get("active") is False and before.active:
            from app.modules.customers.credit_service import customer_credit_service
            owed = customer_credit_service._calculate_outstanding_credit(db, customer_id)
            if owed > 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Customer '{before.customer_name}' still has Rs. {owed:,.2f} outstanding on credit orders. Settle it before deactivating.",
                )
        before_values = {field: getattr(before, field) for field in submitted_fields}

        try:
            updated_customer = repository.customer_repository.update(db, customer_id, customer, user_id)
            if not updated_customer:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Customer with id {customer_id} not found"
                )
            if "max_credit_limit" in submitted_fields:
                # The balances follow the limit; they are never taken from the client.
                updated_customer.initial_credit_amount = updated_customer.max_credit_limit
            # payment/delivery address are rebuilt from the billing/shipping lines: log what was stored.
            for derived in ("payment_address", "delivery_address"):
                if derived in submitted_fields:
                    submitted_fields[derived] = getattr(updated_customer, derived)
            changes = diff_changes(before_values, submitted_fields)
            if changes:
                log_audit(
                    db,
                    user_id=user_id or 0,
                    action="update",
                    entity_type="customer",
                    entity_id=updated_customer.id,
                    changes=changes,
                )
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise self._unique_violation(exc)

        if "max_credit_limit" in submitted_fields:
            from app.modules.customers.credit_service import customer_credit_service
            customer_credit_service.update_customer_credit_balance(db, customer_id)
            db.refresh(updated_customer)

        self._attach_user_names(db, [updated_customer])
        return updated_customer

    def get_customers_page(self, db: Session, page: int, size: int, **filters) -> dict:
        rows, total = repository.customer_repository.get_page(db, page=page, size=size, **filters)
        self._attach_user_names(db, rows)
        return {"items": rows, "total": total, "page": page, "size": size, "pages": -(-total // size)}

    def get_customer_count(self, db: Session) -> int:
        return repository.customer_repository.count(db)

customer_service = CustomerService()


class CouponService:
    """Service for managing coupons and coupon validation"""
    
    def get_all_coupons(self, db: Session, skip: int = 0, limit: int = 100, active_only: bool = False) -> List[CustomerCuponCodes]:
        """Get all coupons with usage count"""
        query = db.query(CustomerCuponCodes).options(
            selectinload(CustomerCuponCodes.products),
            selectinload(CustomerCuponCodes.categories),
            selectinload(CustomerCuponCodes.brands),
        )
        if active_only:
            query = query.filter(CustomerCuponCodes.active == True)
        coupons = query.order_by(CustomerCuponCodes.created_date.desc()).offset(skip).limit(limit).all()
        
        # Batch-load usage counts to avoid N+1
        if coupons:
            coupon_ids = [c.id for c in coupons]
            usage_counts = dict(
                db.query(CouponUsage.coupon_id, func.count(CouponUsage.id))
                .filter(CouponUsage.coupon_id.in_(coupon_ids))
                .group_by(CouponUsage.coupon_id)
                .all()
            )
        else:
            usage_counts = {}

        for coupon in coupons:
            coupon.usage_count = usage_counts.get(coupon.id, 0)
            # Populate product_ids from the many-to-many relationship (already eager-loaded)
            coupon.product_ids = [p.id for p in coupon.products]
            coupon.category_ids = [c.id for c in coupon.categories]
            coupon.brand_ids = [b.id for b in coupon.brands]
        
        return coupons
    
    def get_coupon(self, db: Session, coupon_id: int) -> CustomerCuponCodes:
        """Get a single coupon by ID"""
        coupon = db.query(CustomerCuponCodes).filter(CustomerCuponCodes.id == coupon_id).first()
        if not coupon:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Coupon with id {coupon_id} not found"
            )
        coupon.usage_count = db.query(func.count(CouponUsage.id)).filter(
            CouponUsage.coupon_id == coupon.id
        ).scalar() or 0
        return coupon
    
    def get_coupon_by_code(self, db: Session, coupon_code: str) -> Optional[CustomerCuponCodes]:
        """Get a coupon by its code/barcode"""
        coupon = db.query(CustomerCuponCodes).filter(
            func.upper(CustomerCuponCodes.cupon_code) == (coupon_code or "").strip().upper()
        ).first()
        if coupon:
            coupon.usage_count = db.query(func.count(CouponUsage.id)).filter(
                CouponUsage.coupon_id == coupon.id
            ).scalar() or 0
            # Populate product_ids from the many-to-many relationship
            coupon.product_ids = [p.id for p in coupon.products]
            coupon.category_ids = [c.id for c in coupon.categories]
            coupon.brand_ids = [b.id for b in coupon.brands]
        return coupon
    
    @staticmethod
    def _check_coupon_rules(db: Session, values: dict, exclude_id: Optional[int] = None, check_date: bool = True) -> None:
        """The rules a coupon must satisfy, applied on create and (to the merged values) on update - SAL-10/22."""
        code = (values.get("cupon_code") or "").strip()
        if not code:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Coupon code cannot be blank")
        dup = db.query(CustomerCuponCodes.id).filter(func.upper(CustomerCuponCodes.cupon_code) == code.upper())
        if exclude_id is not None:
            dup = dup.filter(CustomerCuponCodes.id != exclude_id)
        if dup.first():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Coupon code '{code}' already exists")
        if values.get("discount_type") not in ("PERCENT", "AMOUNT"):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="discount_type must be 'PERCENT' or 'AMOUNT'")
        if values.get("discount_type") == "PERCENT" and Decimal(str(values.get("discount_value") or 0)) > 100:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Percent discount cannot exceed 100%")
        if (values.get("limit_for_customer") or 0) > (values.get("limit_by_usage") or 0):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The per-customer limit cannot be more than the total usage limit",
            )
        if check_date and values.get("valid_until_date") and values["valid_until_date"] < tz.today():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Valid-until date cannot be in the past")
        # SAL-22a: an unknown product / category / brand would silently drop the restriction
        from app.modules.products.models import Category, ItemsBrand
        for key, model, label in (("product_ids", Product, "product"), ("category_ids", Category, "category"), ("brand_ids", ItemsBrand, "brand")):
            ids = set(values.get(key) or [])
            if ids:
                found = {r[0] for r in db.query(model.id).filter(model.id.in_(ids)).all()}
                missing = sorted(ids - found)
                if missing:
                    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown {label} id(s): {missing}")

    def create_coupon(self, db: Session, coupon_data: schemas.CustomerCuponCodesCreate) -> CustomerCuponCodes:
        """Create a new coupon"""
        coupon_data.cupon_code = coupon_data.cupon_code.strip()
        self._check_coupon_rules(db, coupon_data.model_dump())
        from app.modules.products.active import ensure_products_active
        ensure_products_active(
            db, [*(coupon_data.product_ids or []), coupon_data.limit_validity_product_id], "adding it to a coupon"
        )
        
        coupon = CustomerCuponCodes(
            cupon_code=coupon_data.cupon_code,
            description=coupon_data.description,
            discount_type=coupon_data.discount_type,
            discount_value=coupon_data.discount_value,
            minimum_invoice_amount=coupon_data.minimum_invoice_amount,
            limit_by_usage=coupon_data.limit_by_usage,
            limit_for_customer=coupon_data.limit_for_customer,
            valid_until_date=coupon_data.valid_until_date,
            active=coupon_data.active,
            limit_validity_product_id=coupon_data.limit_validity_product_id,
        )
        
        db.add(coupon)
        db.flush()  # Flush to get the coupon ID
        
        # Add product restrictions if provided
        if coupon_data.product_ids:
            products = db.query(Product).filter(Product.id.in_(coupon_data.product_ids)).all()
            coupon.products = products
        
        # Add category restrictions if provided
        if coupon_data.category_ids:
            from app.modules.products.models import Category
            categories = db.query(Category).filter(Category.id.in_(coupon_data.category_ids)).all()
            coupon.categories = categories
        
        # Add brand restrictions if provided
        if coupon_data.brand_ids:
            from app.modules.products.models import ItemsBrand
            brands = db.query(ItemsBrand).filter(ItemsBrand.id.in_(coupon_data.brand_ids)).all()
            coupon.brands = brands
        
        db.commit()
        db.refresh(coupon)
        coupon.product_ids = [p.id for p in coupon.products]
        coupon.category_ids = [c.id for c in coupon.categories]
        coupon.brand_ids = [b.id for b in coupon.brands]
        return coupon
    
    def update_coupon(self, db: Session, coupon_id: int, coupon_data: schemas.CustomerCuponCodesUpdate) -> CustomerCuponCodes:
        """Update an existing coupon"""
        coupon = db.query(CustomerCuponCodes).filter(CustomerCuponCodes.id == coupon_id).first()
        if not coupon:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Coupon with id {coupon_id} not found"
            )
        
        update_data = coupon_data.model_dump(exclude_unset=True)
        for required in ("cupon_code", "discount_type", "discount_value", "limit_by_usage", "limit_for_customer", "valid_until_date", "active"):
            if required in update_data and update_data[required] is None:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"{required} cannot be empty")
        if "cupon_code" in update_data:
            update_data["cupon_code"] = update_data["cupon_code"].strip()

        # SAL-10: the merged coupon must pass the same rules as a new one (the date only when it is changed)
        merged = {c.name: getattr(coupon, c.name) for c in CustomerCuponCodes.__table__.columns}
        merged.update(update_data)
        self._check_coupon_rules(
            db, merged, exclude_id=coupon.id,
            check_date="valid_until_date" in update_data and update_data["valid_until_date"] != coupon.valid_until_date,
        )
        
        # Handle product_ids, category_ids, brand_ids separately
        product_ids = update_data.pop('product_ids', None)
        category_ids = update_data.pop('category_ids', None)
        brand_ids = update_data.pop('brand_ids', None)
        
        for field, value in update_data.items():
            setattr(coupon, field, value)
        
        # Update product restrictions if provided (products already on the coupon may stay)
        if product_ids is not None:
            from app.modules.products.active import ensure_products_active
            ensure_products_active(db, set(product_ids) - {p.id for p in coupon.products}, "adding it to a coupon")
            if product_ids:  # If list is not empty
                products = db.query(Product).filter(Product.id.in_(product_ids)).all()
                coupon.products = products
            else:  # If empty list, clear all product restrictions
                coupon.products = []
        
        # Update category restrictions if provided
        if category_ids is not None:
            from app.modules.products.models import Category
            if category_ids:
                categories = db.query(Category).filter(Category.id.in_(category_ids)).all()
                coupon.categories = categories
            else:
                coupon.categories = []
        
        # Update brand restrictions if provided
        if brand_ids is not None:
            from app.modules.products.models import ItemsBrand
            if brand_ids:
                brands = db.query(ItemsBrand).filter(ItemsBrand.id.in_(brand_ids)).all()
                coupon.brands = brands
            else:
                coupon.brands = []
        
        db.commit()
        db.refresh(coupon)
        coupon.usage_count = db.query(func.count(CouponUsage.id)).filter(
            CouponUsage.coupon_id == coupon.id
        ).scalar() or 0
        coupon.product_ids = [p.id for p in coupon.products]
        coupon.category_ids = [c.id for c in coupon.categories]
        coupon.brand_ids = [b.id for b in coupon.brands]
        return coupon
    
    def delete_coupon(self, db: Session, coupon_id: int) -> dict:
        """Delete a coupon (only if not used)"""
        coupon = db.query(CustomerCuponCodes).filter(CustomerCuponCodes.id == coupon_id).first()
        if not coupon:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Coupon with id {coupon_id} not found"
            )
        
        # Check if coupon has been used
        usage_count = db.query(func.count(CouponUsage.id)).filter(
            CouponUsage.coupon_id == coupon_id
        ).scalar() or 0
        
        if usage_count > 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot delete coupon that has been used {usage_count} time(s). Deactivate it instead."
            )
        
        db.delete(coupon)
        db.commit()
        return {"message": "Coupon deleted successfully"}
    
    def validate_coupon(
        self, 
        db: Session, 
        request: schemas.CouponValidationRequest
    ) -> schemas.CouponValidationResponse:
        """Validate a coupon for use on an invoice"""
        
        # Find coupon by code
        coupon = self.get_coupon_by_code(db, request.coupon_code)
        if not coupon:
            return schemas.CouponValidationResponse(
                valid=False,
                message="Coupon not found"
            )
        
        # Check if coupon is active
        if not coupon.active:
            return schemas.CouponValidationResponse(
                valid=False,
                message="Coupon is not active"
            )
        
        # Check expiry date
        if coupon.valid_until_date < tz.today():
            return schemas.CouponValidationResponse(
                valid=False,
                message=f"Coupon expired on {coupon.valid_until_date}"
            )
        
        # Check global usage limit
        total_usage = db.query(func.count(CouponUsage.id)).filter(
            CouponUsage.coupon_id == coupon.id
        ).scalar() or 0
        
        if total_usage >= coupon.limit_by_usage:
            return schemas.CouponValidationResponse(
                valid=False,
                message="Coupon usage limit exceeded"
            )
        
        # Check per-customer usage limit
        customer_usage = db.query(func.count(CouponUsage.id)).filter(
            CouponUsage.coupon_id == coupon.id,
            CouponUsage.customer_id == request.customer_id
        ).scalar() or 0
        
        if customer_usage >= coupon.limit_for_customer:
            return schemas.CouponValidationResponse(
                valid=False,
                message=f"You have already used this coupon {customer_usage} time(s). Limit is {coupon.limit_for_customer}"
            )
        
        # Check product validity restriction (if specified)
        # Use the new products relationship, fallback to legacy single product
        restricted_product_ids = [p.id for p in coupon.products] if coupon.products else []
        if not restricted_product_ids and coupon.limit_validity_product_id:
            # Legacy support: use single product field
            restricted_product_ids = [coupon.limit_validity_product_id]
        
        # Check category restrictions
        restricted_category_ids = [c.id for c in coupon.categories] if coupon.categories else []
        
        # Check brand restrictions
        restricted_brand_ids = [b.id for b in coupon.brands] if coupon.brands else []
        
        # If category or brand restrictions exist, resolve them to product IDs
        if restricted_category_ids or restricted_brand_ids:
            from app.modules.products.models import Product as ProductModel
            category_product_ids = set()
            brand_product_ids = set()
            
            if restricted_category_ids:
                cat_products = db.query(ProductModel.id).filter(
                    ProductModel.category_id.in_(restricted_category_ids)
                ).all()
                category_product_ids = {p.id for p in cat_products}
            
            if restricted_brand_ids:
                brand_products = db.query(ProductModel.id).filter(
                    ProductModel.items_brand_id.in_(restricted_brand_ids)
                ).all()
                brand_product_ids = {p.id for p in brand_products}
            
            # Merge: restricted products = explicit products + products from restricted categories/brands
            all_restricted = set(restricted_product_ids)
            if category_product_ids:
                all_restricted.update(category_product_ids)
            if brand_product_ids:
                all_restricted.update(brand_product_ids)
            restricted_product_ids = list(all_restricted)
        
        # Calculate the applicable subtotal (excluding restricted products)
        # This is the subtotal AFTER item discounts but BEFORE invoice discount
        applicable_subtotal = Decimal("0")
        
        if restricted_product_ids:
            # Restricted products = products that CANNOT use this coupon
            # Calculate subtotal only for NON-restricted products
            has_eligible_products = False
            for item in (request.line_items or []):
                if item.product_id not in restricted_product_ids:
                    applicable_subtotal += Decimal(str(item.quantity)) * Decimal(str(item.selling_price))
                    has_eligible_products = True
            
            if not has_eligible_products:
                return schemas.CouponValidationResponse(
                    valid=False,
                    message="Coupon cannot be applied to the restricted products in this invoice"
                )
            
            # Check if eligible products meet minimum amount
            if applicable_subtotal < coupon.minimum_invoice_amount:
                return schemas.CouponValidationResponse(
                    valid=False,
                    message=f"Minimum amount for eligible products is Rs. {coupon.minimum_invoice_amount} (current: Rs. {applicable_subtotal})"
                )
        else:
            # No product restriction - coupon applies to all products
            applicable_subtotal = request.invoice_subtotal
            if applicable_subtotal < coupon.minimum_invoice_amount:
                return schemas.CouponValidationResponse(
                    valid=False,
                    message=f"Minimum invoice amount is Rs. {coupon.minimum_invoice_amount}"
                )
        
        # Calculate coupon discount on applicable subtotal
        # Coupon is applied BEFORE invoice discount (Step 4), so no invoice discount deduction here
        if coupon.discount_type == "PERCENT":
            calculated_discount = (applicable_subtotal * coupon.discount_value) / 100
        else:  # AMOUNT
            calculated_discount = min(coupon.discount_value, applicable_subtotal)
        
        return schemas.CouponValidationResponse(
            valid=True,
            coupon_id=coupon.id,
            discount_type=coupon.discount_type,
            discount_value=coupon.discount_value,
            calculated_discount=calculated_discount,
            message=f"Coupon valid! Discount: Rs. {calculated_discount:.2f}"
        )
    
    def record_coupon_usage(
        self, 
        db: Session, 
        coupon_id: int, 
        customer_id: int, 
        invoice_id: int, 
        discount_amount: Decimal
    ) -> CouponUsage:
        """Record coupon usage after invoice is created"""
        usage = CouponUsage(
            coupon_id=coupon_id,
            customer_id=customer_id,
            invoice_id=invoice_id,
            discount_amount=discount_amount,
            used_date=tz.now()
        )
        db.add(usage)
        db.commit()
        db.refresh(usage)
        return usage
    
    def get_coupon_usage_history(self, db: Session, coupon_id: int, skip: int = 0, limit: int = 100) -> List[CouponUsage]:
        """Get usage history for a coupon with customer and invoice details"""
        from app.modules.sales.models import Invoice
        
        usage_records = db.query(
            CouponUsage,
            Invoice.invoice_no,
            Customer.customer_name
        ).join(
            Invoice, CouponUsage.invoice_id == Invoice.id, isouter=True
        ).join(
            Customer, CouponUsage.customer_id == Customer.id, isouter=True
        ).filter(
            CouponUsage.coupon_id == coupon_id
        ).order_by(CouponUsage.used_date.desc()).offset(skip).limit(limit).all()
        
        # Enrich usage objects with invoice_no and customer_name
        result = []
        for usage, invoice_no, customer_name in usage_records:
            usage.invoice_no = invoice_no
            usage.customer_name = customer_name
            result.append(usage)
        
        return result

coupon_service = CouponService()


class VoucherService:
    """Service for managing gift vouchers"""
    
    def get_all_vouchers(self, db: Session, skip: int = 0, limit: int = 100, active_only: bool = False) -> List[CustomerGiftVoucher]:
        """Get all vouchers"""
        query = db.query(CustomerGiftVoucher)
        if active_only:
            query = query.filter(CustomerGiftVoucher.status == "active")
        return query.order_by(CustomerGiftVoucher.created_at.desc()).offset(skip).limit(limit).all()
    
    def get_voucher(self, db: Session, voucher_id: int) -> CustomerGiftVoucher:
        """Get a single voucher by ID"""
        voucher = db.query(CustomerGiftVoucher).filter(CustomerGiftVoucher.id == voucher_id).first()
        if not voucher:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Voucher with id {voucher_id} not found"
            )
        return voucher
    
    def get_voucher_by_barcode(self, db: Session, barcode_no: str) -> Optional[CustomerGiftVoucher]:
        """Get a voucher by its barcode"""
        return db.query(CustomerGiftVoucher).filter(
            CustomerGiftVoucher.barcode_no == barcode_no
        ).first()
    
    @staticmethod
    def _ensure_invoice_exists(db: Session, invoice_no: Optional[str]) -> None:
        if not invoice_no:
            return
        from app.modules.sales.models import Invoice
        if not db.query(Invoice.id).filter(Invoice.invoice_no == invoice_no).first():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invoice '{invoice_no}' was not found",
            )

    def create_voucher(self, db: Session, voucher_data: schemas.GiftVoucherCreate, user_id: Optional[int] = None) -> CustomerGiftVoucher:
        """Create a new gift voucher"""
        if voucher_data.branch_code:
            from app.common.branch_validation import validate_branch_is_active
            validate_branch_is_active(db, voucher_data.branch_code)
        self._ensure_invoice_exists(db, voucher_data.purchased_invoice_no)
        # Advisory lock to serialise concurrent voucher creation with same barcode
        from sqlalchemy import text
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"voucher_barcode_{voucher_data.barcode_no}"})

        # Check if barcode already exists (now safe under lock)
        existing = db.query(CustomerGiftVoucher).filter(
            CustomerGiftVoucher.barcode_no == voucher_data.barcode_no
        ).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Voucher with barcode '{voucher_data.barcode_no}' already exists"
            )
        
        voucher = CustomerGiftVoucher(
            barcode_no=voucher_data.barcode_no,
            amount=voucher_data.amount,
            balance=voucher_data.amount,  # Initially, balance equals amount
            date=tz.today(),
            valid_period_in_months=voucher_data.valid_period_in_months,
            status="active",
            purchased_invoice_no=voucher_data.purchased_invoice_no,
            # Payment details for cashbook tracking
            payment_method=voucher_data.payment_method or "cash",
            branch_code=voucher_data.branch_code,
            customer_name=voucher_data.customer_name or "Walk-in Customer",
        )
        
        db.add(voucher)
        db.flush()  # need voucher.id for the GL reference

        # ── GL Hook: Dr cash/bank / Cr 2510 in the SAME transaction as the voucher ──
        # (previously the voucher was committed first and the JE was only added to
        # the session afterwards, never committed). A failed posting is recorded in
        # gl_posting_failures by GLPostingService; the voucher sale itself stands.
        try:
            from app.modules.sales.accounting_integration import SalesAccountingIntegration
            gl_svc = SalesAccountingIntegration(db)
            gl_svc.post_gift_voucher_sale_to_gl(voucher, user_id=user_id or 0)
        except Exception as e:
            import logging
            logging.getLogger(__name__).error(f"Gift voucher sale GL posting failed: {e}")
            try:
                from app.modules.finance.gl_posting_service import record_gl_commit_failure
                record_gl_commit_failure(
                    db,
                    reference_type="GiftVoucherSale",
                    reference_id=voucher.id,
                    reference_no=voucher.barcode_no,
                    error=e,
                    branch_code=voucher.branch_code,
                    transaction_type="Sale",
                    user_id=user_id,
                )
            except Exception:
                pass

        log_audit(db, user_id=user_id or 0, action="create", entity_type="gift_voucher", entity_id=voucher.id,
                  changes={"barcode_no": voucher.barcode_no, "amount": str(voucher.amount), "branch_code": voucher.branch_code})
        db.commit()
        db.refresh(voucher)
        return voucher
    
    def _get_expiry_date(self, voucher: CustomerGiftVoucher) -> date:
        """Calculate voucher expiry date"""
        from dateutil.relativedelta import relativedelta
        return voucher.date + relativedelta(months=voucher.valid_period_in_months)
    
    def _is_expired(self, voucher: CustomerGiftVoucher) -> bool:
        """Check if voucher is expired"""
        return tz.today() > self._get_expiry_date(voucher)
    
    def validate_voucher(
        self,
        db: Session,
        request: schemas.VoucherValidationRequest
    ) -> schemas.VoucherValidationResponse:
        """
        Validate a voucher for use on an invoice.
        
        IMPORTANT: Vouchers can only be used ONE TIME for the FULL amount.
        Partial redemptions are not allowed. If the voucher balance exceeds
        the invoice amount, the excess is forfeited (not carried forward).
        """
        
        # Find voucher by barcode
        voucher = self.get_voucher_by_barcode(db, request.barcode_no)
        if not voucher:
            return schemas.VoucherValidationResponse(
                valid=False,
                message="Voucher not found"
            )
        
        # Check if voucher is active (not already used)
        # Re-query with lock to prevent race condition
        voucher = db.query(CustomerGiftVoucher).filter(
            CustomerGiftVoucher.id == voucher.id
        ).with_for_update().first()
        
        if voucher.status != "active":
            status_messages = {
                "fully_claimed": "This voucher has already been used",
                "expired": "This voucher has expired",
            }
            return schemas.VoucherValidationResponse(
                valid=False,
                message=status_messages.get(voucher.status, f"Voucher is {voucher.status}")
            )
        
        # Check if expired
        expiry_date = self._get_expiry_date(voucher)
        if self._is_expired(voucher):
            # Update status to expired
            voucher.status = "expired"
            db.commit()

            # ── GL Hook: Post gift voucher expiry/breakage to GL ──
            # GLPostingService.post() only flushes and get_db never commits, so the
            # breakage JE must be committed here or it is silently discarded.
            _v_id, _v_no = voucher.id, voucher.barcode_no
            _v_branch = getattr(voucher, "branch_code", None)
            try:
                from app.modules.sales.accounting_integration import SalesAccountingIntegration
                gl_svc = SalesAccountingIntegration(db)
                gl_svc.post_gift_voucher_expiry_to_gl(voucher, user_id=0)
                db.commit()
            except Exception as e:
                import logging
                logging.getLogger(__name__).error(f"Gift voucher expiry GL posting failed: {e}")
                try:
                    db.rollback()
                except Exception:
                    pass
                from app.modules.finance.gl_posting_service import record_gl_commit_failure
                record_gl_commit_failure(
                    db,
                    reference_type="GiftVoucherExpiry",
                    reference_id=_v_id,
                    reference_no=_v_no,
                    error=e,
                    branch_code=_v_branch,
                    marker=f"GiftVoucherExpiry ID: {_v_id}",
                )

            return schemas.VoucherValidationResponse(
                valid=False,
                message=f"Voucher expired on {expiry_date}"
            )
        
        # Check if balance is available (should always be full amount for unused voucher)
        if voucher.balance <= 0:
            voucher.status = "fully_claimed"
            db.commit()
            return schemas.VoucherValidationResponse(
                valid=False,
                message="This voucher has already been used"
            )
        
        # ONE-TIME FULL USAGE: The entire voucher balance will be applied.
        # If invoice amount is less than voucher balance, excess is forfeited.
        redeemable_amount = min(voucher.balance, request.invoice_amount_due)
        
        # Build appropriate message
        if voucher.balance > request.invoice_amount_due:
            message = (f"Voucher valid! Full value: Rs. {voucher.balance:.2f}. "
                      f"Rs. {redeemable_amount:.2f} will be applied. "
                      f"Note: Remaining Rs. {(voucher.balance - redeemable_amount):.2f} will be forfeited (one-time use only).")
        else:
            message = f"Voucher valid! Full amount Rs. {voucher.balance:.2f} will be applied."
        
        return schemas.VoucherValidationResponse(
            valid=True,
            voucher_id=voucher.id,
            barcode_no=voucher.barcode_no,
            original_amount=voucher.amount,
            balance=voucher.balance,
            redeemable_amount=redeemable_amount,
            expiry_date=expiry_date,
            message=message
        )
    
    def redeem_voucher(
        self,
        db: Session,
        voucher_id: int,
        invoice_id: int,
        invoice_no: str,
        amount_to_redeem: Decimal
    ) -> VoucherUsage:
        """Redeem voucher for an invoice"""
        # Lock the voucher row to prevent race condition
        voucher = db.query(CustomerGiftVoucher).filter(
            CustomerGiftVoucher.id == voucher_id
        ).with_for_update().first()
        
        if not voucher:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Voucher not found"
            )
        
        # Validate amount
        if amount_to_redeem <= 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Redeem amount must be greater than 0"
            )
        
        if amount_to_redeem > voucher.balance:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Amount exceeds voucher balance. Available: Rs. {voucher.balance}"
            )
        
        # Create usage record
        usage = VoucherUsage(
            voucher_id=voucher_id,
            invoice_id=invoice_id,
            amount_used=amount_to_redeem,
            used_date=tz.now()
        )
        db.add(usage)
        
        # Update voucher balance
        voucher.balance = voucher.balance - amount_to_redeem
        
        # If fully claimed, update status
        if voucher.balance <= 0:
            voucher.status = "fully_claimed"
            voucher.claimed_date = tz.now()
            voucher.claimed_invoice_no = invoice_no
        
        db.commit()
        db.refresh(usage)
        return usage
    
    def get_voucher_usage_history(self, db: Session, voucher_id: int, skip: int = 0, limit: int = 100) -> List[VoucherUsage]:
        """Get usage history for a voucher"""
        from app.modules.sales.models import Invoice
        
        usage_records = db.query(
            VoucherUsage,
            Invoice.invoice_no
        ).join(
            Invoice, VoucherUsage.invoice_id == Invoice.id, isouter=True
        ).filter(
            VoucherUsage.voucher_id == voucher_id
        ).order_by(VoucherUsage.used_date.desc()).offset(skip).limit(limit).all()
        
        result = []
        for usage, invoice_no in usage_records:
            usage.invoice_no = invoice_no
            result.append(usage)
        
        return result
    
    def _locked_voucher(self, db: Session, voucher_id: int, user=None) -> CustomerGiftVoucher:
        """The voucher, held until commit (a sale redeeming it waits); 404 for a voucher of another branch."""
        from app.auth.dependencies import validate_branch_access

        voucher = db.query(CustomerGiftVoucher).filter(CustomerGiftVoucher.id == voucher_id).with_for_update().first()
        if not voucher or (user is not None and voucher.branch_code and not validate_branch_access(user, voucher.branch_code)):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Voucher with id {voucher_id} not found")
        return voucher

    def update_voucher(self, db: Session, voucher_id: int, voucher_data: schemas.GiftVoucherUpdate, user=None) -> CustomerGiftVoucher:
        """Update an existing voucher"""
        voucher = self._locked_voucher(db, voucher_id, user)
        
        # Check if voucher has been used - only allow limited updates
        usage_count = db.query(func.count(VoucherUsage.id)).filter(
            VoucherUsage.voucher_id == voucher_id
        ).scalar() or 0
        
        if usage_count > 0 and voucher_data.amount is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot change amount of a voucher that has been used"
            )
        # SAL-13: the sale of the voucher is already booked (cash in, 2510 liability) at its amount, so the face
        # value cannot drift from the balance or the ledger: refund (delete) it and issue a new one instead.
        if voucher_data.amount is not None and Decimal(str(voucher_data.amount)) != Decimal(str(voucher.amount)):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The amount of a sold voucher cannot be changed. Refund it and issue a new voucher instead.",
            )
        if voucher_data.status is not None and voucher_data.status != voucher.status and voucher.status != "active":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"A {voucher.status} voucher cannot be changed to '{voucher_data.status}'.",
            )
        if voucher_data.purchased_invoice_no != voucher.purchased_invoice_no:
            self._ensure_invoice_exists(db, voucher_data.purchased_invoice_no)

        update_data = voucher_data.model_dump(exclude_unset=True)
        update_data.pop("amount", None)
        changes = diff_changes({k: getattr(voucher, k, None) for k in update_data}, update_data)
        if changes:
            log_audit(db, user_id=getattr(user, "id", 0), action="update", entity_type="gift_voucher", entity_id=voucher_id, changes=changes)
        for key, value in update_data.items():
            if hasattr(voucher, key):
                setattr(voucher, key, value)
        
        db.commit()
        db.refresh(voucher)
        return voucher
    
    def delete_voucher(self, db: Session, voucher_id: int, user=None) -> dict:
        """Delete (refund) a voucher (only if not used).

        For an unredeemed voucher, deletion is treated as a refund:
        the outstanding-voucher liability (2510) is reversed against cash.
        """
        voucher = self._locked_voucher(db, voucher_id, user)
        
        # Check if voucher has been used
        usage_count = db.query(func.count(VoucherUsage.id)).filter(
            VoucherUsage.voucher_id == voucher_id
        ).scalar() or 0
        
        if usage_count > 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot delete voucher that has been used {usage_count} time(s)"
            )
        # An expired voucher's value is already income (breakage): refunding it
        # would pay the cash out a second time.
        if voucher.status != "active" or self._is_expired(voucher):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only an active, unexpired voucher can be refunded",
            )

        # ── GL Hook: Post voucher refund (Dr 2510 Voucher Liability / Cr 1010 Cash) ──
        # In the same transaction as the deletion: the refund is booked once, or not at all.
        user_id = getattr(user, "id", 0)
        refund_amount = Decimal(str(voucher.amount or 0))
        log_audit(db, user_id=user_id, action="refund", entity_type="gift_voucher", entity_id=voucher_id,
                  changes={"barcode_no": voucher.barcode_no, "amount": str(refund_amount), "branch_code": voucher.branch_code})
        if refund_amount > 0:
            from app.modules.sales.accounting_integration import SalesAccountingIntegration
            SalesAccountingIntegration(db).post_gift_voucher_refund_to_gl(voucher, refund_amount, user_id=user_id)
            db.flush()

        db.delete(voucher)
        db.commit()
        return {"message": "Voucher deleted successfully"}
    
    def redeem_voucher_api(self, db: Session, request: schemas.VoucherRedeemRequest) -> schemas.VoucherRedeemResponse:
        """API wrapper for redeeming a voucher"""
        # Find voucher by barcode
        voucher = self.get_voucher_by_barcode(db, request.barcode_no)
        if not voucher:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Voucher not found"
            )
        
        # Get invoice to get the invoice_no
        from app.modules.sales.models import Invoice
        invoice = db.query(Invoice).filter(Invoice.id == request.invoice_id).first()
        if not invoice:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Invoice not found"
            )
        
        # Redeem
        self.redeem_voucher(
            db, 
            voucher.id, 
            request.invoice_id, 
            invoice.invoice_no, 
            request.amount_to_redeem
        )
        
        # Refresh voucher to get updated balance
        db.refresh(voucher)
        
        return schemas.VoucherRedeemResponse(
            success=True,
            voucher_id=voucher.id,
            amount_redeemed=request.amount_to_redeem,
            remaining_balance=voucher.balance,
            message=f"Successfully redeemed Rs. {request.amount_to_redeem:.2f}. Remaining balance: Rs. {voucher.balance:.2f}"
        )

voucher_service = VoucherService()

class CustomerContactPersonService:
    """Contact persons of a business customer. At most one is primary."""

    def _business_customer(self, db: Session, customer_id: int) -> Customer:
        customer = repository.customer_repository.get_by_id(db, customer_id)
        if not customer:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Customer with id {customer_id} not found",
            )
        if customer.customer_type != "business":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Contact persons can only be added to business customers",
            )
        return customer

    def _owned(self, db: Session, customer_id: int, contact_id: int) -> CustomerContactPerson:
        contact = db.query(CustomerContactPerson).filter(
            CustomerContactPerson.id == contact_id,
            CustomerContactPerson.customer_id == customer_id,
        ).first()
        if not contact:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Contact person with id {contact_id} not found for this customer",
            )
        return contact

    @staticmethod
    def _clear_primary(db: Session, customer_id: int, except_id: Optional[int] = None) -> None:
        q = db.query(CustomerContactPerson).filter(
            CustomerContactPerson.customer_id == customer_id,
            CustomerContactPerson.is_primary == True,  # noqa: E712
        )
        if except_id is not None:
            q = q.filter(CustomerContactPerson.id != except_id)
        q.update({"is_primary": False}, synchronize_session=False)

    def list_contacts(self, db: Session, customer_id: int) -> List[CustomerContactPerson]:
        if not repository.customer_repository.get_by_id(db, customer_id):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Customer with id {customer_id} not found",
            )
        return (
            db.query(CustomerContactPerson)
            .filter(CustomerContactPerson.customer_id == customer_id)
            .order_by(CustomerContactPerson.is_primary.desc(), CustomerContactPerson.id)
            .all()
        )

    def create_contact(
        self, db: Session, customer_id: int, data: schemas.CustomerContactPersonCreate, user_id: int
    ) -> CustomerContactPerson:
        self._business_customer(db, customer_id)
        # Serialize concurrent contact changes for this customer (one primary at a time).
        db.query(Customer.id).filter(Customer.id == customer_id).with_for_update().first()
        existing = db.query(CustomerContactPerson).filter(
            CustomerContactPerson.customer_id == customer_id
        ).count()
        values = data.model_dump()
        # The first contact is primary by default.
        is_primary = bool(values["is_primary"]) or existing == 0
        if is_primary:
            self._clear_primary(db, customer_id)
        values["is_primary"] = is_primary
        contact = CustomerContactPerson(
            **values, customer_id=customer_id, created_by=user_id, updated_by=user_id
        )
        db.add(contact)
        db.commit()
        db.refresh(contact)
        return contact

    def update_contact(
        self, db: Session, customer_id: int, contact_id: int,
        data: schemas.CustomerContactPersonUpdate, user_id: int,
    ) -> CustomerContactPerson:
        contact = self._owned(db, customer_id, contact_id)
        db.query(Customer.id).filter(Customer.id == customer_id).with_for_update().first()
        values = data.model_dump(exclude_unset=True)
        if values.get("is_primary") is False and contact.is_primary:
            raise HTTPException(status_code=400, detail="A customer needs one primary contact; make another contact primary instead.")
        if values.get("is_primary"):
            self._clear_primary(db, customer_id, except_id=contact_id)
        for field, value in values.items():
            setattr(contact, field, value)
        contact.updated_by = user_id
        db.commit()
        db.refresh(contact)
        return contact

    def delete_contact(self, db: Session, customer_id: int, contact_id: int) -> None:
        contact = self._owned(db, customer_id, contact_id)
        was_primary = contact.is_primary
        db.delete(contact)
        db.flush()
        if was_primary:
            # Promote the oldest remaining contact so a primary always exists.
            nxt = (
                db.query(CustomerContactPerson)
                .filter(CustomerContactPerson.customer_id == customer_id)
                .order_by(CustomerContactPerson.id)
                .first()
            )
            if nxt:
                nxt.is_primary = True
        db.commit()


contact_person_service = CustomerContactPersonService()
