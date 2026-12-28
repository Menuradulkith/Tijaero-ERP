from typing import List, Optional
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from fastapi import HTTPException, status
from app.common.audit import log_audit, diff_changes
from app.common.concurrency import ensure_not_stale, integrity_error_detail, is_unique_violation
from app.modules.products import repository, schemas, models

# Unique index (see alembic s66_catalog_unique_guards) → user-facing message,
# for when two concurrent saves both pass the service's pre-checks.
PRODUCT_UNIQUE_MESSAGES = {
    "uq_products_name_ci": "A product with this name already exists.",
    "uq_products_item_code_ci": "A product with this item code already exists.",
    "uq_products_name_lower": "A product with this name already exists.",
    "uq_products_item_code_lower": "A product with this item code already exists.",
    "products_item_code_key": "A product with this item code already exists.",
}
CATEGORY_UNIQUE_MESSAGES = {
    "uq_category_name_ci": "A category with this name already exists.",
    "uq_category_code_ci": "A category with this code already exists.",
    "uq_category_name_lower": "A category with this name already exists.",
    "uq_category_code_lower": "A category with this code already exists.",
}
BRAND_UNIQUE_MESSAGES = {
    "uq_items_brand_name_ci": "A brand with this name already exists.",
    "uq_items_brand_code_ci": "A brand with this code already exists.",
    "uq_items_brand_name_lower": "A brand with this name already exists.",
    "uq_items_brand_code_lower": "A brand with this code already exists.",
}


def _duplicate_error(exc: IntegrityError, messages: dict, default: str) -> HTTPException:
    """Turn a unique-index violation into a 409 naming the clashing field.
    Any other integrity error (e.g. a category that was just deleted) is a
    400 with its own message — never reported as "already exists"."""
    if not is_unique_violation(exc):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=integrity_error_detail(exc))
    raw = str(getattr(exc, "orig", exc))
    for index_name, message in messages.items():
        if index_name in raw:
            return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=message)
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=default)


def _lock_row(db: Session, model, row_id: int):
    """Row lock, so a stale check and the write that follows it can't
    interleave with a concurrent save of the same row."""
    # FOR NO KEY UPDATE (key_share=True): we never change the primary key, so
    # there is no need to block other transactions' FK checks (KEY SHARE) on
    # this row, e.g. invoice or PO lines being inserted for this product.
    return db.query(model).filter(model.id == row_id).with_for_update(key_share=True).first()


def _share_locked(db: Session, model, row_id: int):
    """Current row, held FOR SHARE: a concurrent update of it (e.g. deactivating) waits for us."""
    return (
        db.query(model).filter(model.id == row_id).populate_existing()
        .with_for_update(read=True, of=model).first()
    )


def _touch(record) -> None:
    """Bump updated_at on a row whose related data changed, so optimistic
    concurrency checks against it see the change."""
    from app.core import timezone as tz

    record.updated_at = tz.now()


def _validate_minimum_price(
    minimum_price: Optional[float], cost_price: Optional[float], selling_price: Optional[float] = None
) -> None:
    """selling >= minimum >= cost. The tier endpoints already enforced this; the
    product-level paths only checked the cost side, so a minimum above the selling
    price (which makes the product unsellable) was accepted."""
    if minimum_price is not None and cost_price is not None and float(minimum_price) < float(cost_price):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Minimum selling price cannot be less than cost price."
        )
    if minimum_price is not None and selling_price is not None and float(minimum_price) > float(selling_price):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Minimum selling price cannot be greater than the selling price."
        )


def _refuse_if_in_use(db: Session, condition, label: str) -> None:
    """An in-use category/brand stays active: active products must be moved or deactivated first."""
    count = db.query(models.Product.id).filter(condition, models.Product.active == True).count()
    if count:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"{count} active product(s) use this {label}. Move or deactivate them before deactivating the {label}.",
        )


def _sync_default_tier(db: Session, product_id: int, cost, selling, website, minimum, user_id) -> None:
    """The "Default" price tier created with the product follows later product price edits
    (other tiers are managed on their own). Minimum stays within cost..selling."""
    from app.core import timezone as tz
    from app.modules.products.price_tier_models import ProductPriceTier

    tier = (
        db.query(ProductPriceTier)
        .filter(ProductPriceTier.product_id == product_id, ProductPriceTier.remark == "Default")
        .order_by(ProductPriceTier.id)
        .first()
    )
    if tier is None or cost is None:
        return
    sell = selling if selling is not None else cost
    low = minimum if minimum is not None else sell
    tier.cost_price = cost
    tier.selling_price = sell
    tier.minimum_selling_price = min(max(float(low), float(cost)), float(sell))
    tier.website_price = website
    tier.updated_at = tz.now()
    tier.updated_by = user_id


def _require_design_complete(db: Session, product_id: int) -> None:
    """A product can only become active once its Design Brief, Design Detail and BOM Structure are confirmed."""
    from app.modules.products.active import unconfirmed_design_tabs

    missing = unconfirmed_design_tabs(db, product_id)
    if missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"This product cannot be made active yet. Complete and confirm first: {', '.join(missing)}.",
        )


def _require_active_refs(db: Session, category_id: Optional[int], brand_id: Optional[int],
                         product_type_id: Optional[int] = None, hs_code_id: Optional[int] = None) -> None:
    """A new product (or a changed category/brand/type/HS code, or one being activated) must point at
    active ones. Category and brand are share-locked, so they can't be deactivated until this save ends."""
    for model, ref_id, label, display in (
        (models.ProductType, product_type_id, "Product type", lambda r: r.name),
        (models.HsCode, hs_code_id, "HS code", lambda r: r.code),
    ):
        if ref_id is None:
            continue
        row = db.query(model).filter(model.id == ref_id).first()
        if row is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"{label} with id {ref_id} not found.")
        if not row.active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{label} '{display(row)}' is inactive and cannot be assigned to a product.",
            )
    if category_id is not None:
        category = _share_locked(db, models.Category, category_id)
        if category is not None and not category.active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Category '{category.name.strip()}' is inactive and cannot be assigned to a product.",
            )
    if brand_id is not None:
        brand = _share_locked(db, models.ItemsBrand, brand_id)
        if brand is not None and not brand.active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Brand '{brand.brand_name.strip()}' is inactive and cannot be assigned to a product.",
            )

STOCKED_ITEM_TYPE = "inventory"


def _require_active_material(db: Session, material_id: int) -> None:
    """A product may only be linked to an existing, active Item Catalog item."""
    from app.modules.materials.models import Material

    material = db.query(Material).filter(Material.id == material_id).first()
    if material is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Item with id {material_id} not found.")
    if not material.active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Item '{material.name.strip()}' is inactive and cannot be linked to a product.",
        )


def _attach_user_names(db: Session, records: List) -> None:
    """Resolve created_by/updated_by ids to display names, in one batched
    query, and stamp them onto each record as dynamic attributes. Shared
    across Product/Category/Brand — all follow the same AuditMixin shape."""
    from app.auth.models import User

    user_ids = {
        uid for r in records for uid in (getattr(r, "created_by", None), getattr(r, "updated_by", None)) if uid
    }
    if not user_ids:
        for r in records:
            r.created_by_name = None
            r.updated_by_name = None
        return

    users = db.query(User).filter(User.id.in_(user_ids)).all()
    name_map = {
        u.id: (f"{u.first_name or ''} {u.last_name or ''}".strip() or u.username)
        for u in users
    }
    for r in records:
        r.created_by_name = name_map.get(getattr(r, "created_by", None))
        r.updated_by_name = name_map.get(getattr(r, "updated_by", None))


def _attach_minimum_prices(db: Session, products: List) -> None:
    """Stamp each product's current (latest) minimum selling price, in one
    batched query — same shape as _attach_user_names above."""
    price_by_product = repository.minimum_price_repository.get_current_for_products(
        db, [p.id for p in products]
    )
    for p in products:
        p.minimum_selling_price = price_by_product.get(p.id)


def _attach_preferred_suppliers(db: Session, products: List) -> None:
    """Stamp each product's preferred-supplier company name, in one batched
    query — same shape as _attach_user_names above."""
    from app.modules.purchasing.repository import SupplierProductRepository

    name_by_product = SupplierProductRepository(db).get_preferred_for_products(
        [p.id for p in products]
    )
    for p in products:
        p.preferred_supplier_name = name_by_product.get(p.id)


class ProductService:
    def get_product(self, db: Session, product_id: int) -> schemas.Product:
        product = repository.product_repository.get_by_id(db, product_id)
        if not product:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product with id {product_id} not found"
            )
        _attach_user_names(db, [product])
        _attach_minimum_prices(db, [product])
        _attach_preferred_suppliers(db, [product])
        return product

    def get_all_products(self, db: Session, skip: int = 0, limit: int = 100, active_only: bool = True) -> List[schemas.Product]:
        products = repository.product_repository.get_all(db, skip, limit, active_only)
        _attach_user_names(db, products)
        _attach_minimum_prices(db, products)
        _attach_preferred_suppliers(db, products)
        return products

    def products_page(self, db: Session, page: int, size: int, **filters) -> dict:
        rows, total = repository.products_page(db, page=page, size=size, **filters)
        _attach_user_names(db, rows)
        _attach_minimum_prices(db, rows)
        _attach_preferred_suppliers(db, rows)
        for r in rows:
            r.category_name = r.category.name if r.category else None
            r.brand_name = r.brand.brand_name if r.brand else None
        return {"items": rows, "total": total, "page": page, "size": size, "pages": -(-total // size)}

    def search_products(self, db: Session, query: str, skip: int = 0, limit: int = 100) -> List[schemas.Product]:
        products = repository.product_repository.search(db, query, skip, limit)
        _attach_user_names(db, products)
        _attach_minimum_prices(db, products)
        _attach_preferred_suppliers(db, products)
        return products

    def create_product(self, db: Session, product: schemas.ProductCreate, user_id: int) -> schemas.Product:
        # item_code is generated server-side (ProductRepository.create), so
        # there's no user-supplied code to pre-check for a duplicate here.
        existing_name = repository.product_repository.get_by_name(db, product.name)
        if existing_name:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Product with name '{product.name}' already exists"
            )

        if product.selling_price is not None and product.selling_price < product.cost_price:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Selling price cannot be less than cost price."
            )
        if product.website_price is not None and product.website_price > 0 and product.website_price < product.cost_price:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Website price cannot be less than cost price."
            )
        _validate_minimum_price(product.minimum_selling_price, product.cost_price, product.selling_price)
        _require_active_refs(db, product.category_id, product.items_brand_id, product.product_type_id, product.hs_code_id)
        if product.material_id is not None:
            _require_active_material(db, product.material_id)

        # A new product has no Design Brief / Design Detail / BOM Structure yet, so it always
        # starts inactive; it is activated once those are confirmed (see update_product).
        product = product.model_copy(update={"active": False, "website_active": False})

        # Product, default price tier, initial minimum price and audit row all
        # commit together. The pre-checks above only give friendly messages;
        # the unique indexes (s66) catch concurrent duplicates.
        try:
            created = repository.product_repository.create(db, product, user_id)
            if product.minimum_selling_price is not None:
                repository.minimum_price_repository.create(
                    db, created.id, product.minimum_selling_price, commit=False
                )
            log_audit(
                db,
                user_id=user_id or 0,
                action="create",
                entity_type="product",
                entity_id=created.id,
                changes={"name": created.name, "item_code": created.item_code},
            )
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise _duplicate_error(exc, PRODUCT_UNIQUE_MESSAGES, "A product with this name or item code already exists.")
        db.refresh(created)
        _attach_user_names(db, [created])
        _attach_minimum_prices(db, [created])
        _attach_preferred_suppliers(db, [created])
        return created

    def update_product(self, db: Session, product_id: int, product: schemas.ProductUpdate, user_id: int) -> schemas.Product:
        # Row lock: the stale check below and the write must not interleave
        # with another save of the same product.
        curr_product = _lock_row(db, models.Product, product_id)
        if not curr_product:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product with id {product_id} not found"
            )
        ensure_not_stale(curr_product.updated_at, product.expected_updated_at, f"Product '{curr_product.name}'", product.expected_version)

        if product.name:
            existing_name = repository.product_repository.get_by_name(db, product.name)
            if existing_name and existing_name.id != product_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Product with name '{product.name}' already exists"
                )

        # Tracking type decides how stock rows are shaped (one row per serial
        # unit vs. one row per lot), so it can't change once stock exists.
        if product.tracking_type is not None and product.tracking_type != curr_product.tracking_type:
            from app.modules.inventory.models import SalesStock, CompanyAssets
            has_stock = (
                db.query(SalesStock.id).filter(SalesStock.product_id == product_id).first()
                or db.query(CompanyAssets.id).filter(CompanyAssets.product_id == product_id).first()
            )
            if has_stock:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Tracking type cannot be changed because this product already has stock records.",
                )

        # The item link decides whose stock the product sells: it can't move while
        # the product's own stock rows are still live.
        if "material_id" in product.model_fields_set and product.material_id != curr_product.material_id:
            from app.modules.inventory.models import SalesStock
            if product.material_id is not None:
                _require_active_material(db, product.material_id)
            if db.query(SalesStock.id).filter(SalesStock.product_id == product_id, SalesStock.is_active.is_(True)).first():
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="This product has stock, so its Item Catalog item cannot be changed. "
                           "Sell, return or adjust the stock first.",
                )

        # Only the switch to active is checked: products already active stay usable.
        if product.active and not curr_product.active:
            _require_design_complete(db, product_id)

        # A product with stock on hand stays active: deactivating it would strand that stock.
        if product.active is False and curr_product.active:
            from app.modules.inventory.models import SalesStock
            on_hand = db.query(SalesStock.id).filter(
                SalesStock.product_id == product_id,
                SalesStock.status.in_(("available", "reserved", "frozen", "damaged", "in_transit", "transfer_pending")),
            ).first()
            if on_hand:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="This product still has stock on hand. Sell, return or adjust the stock before deactivating it.",
                )

        new_cost_price = product.cost_price if product.cost_price is not None else curr_product.cost_price
        new_selling_price = product.selling_price if product.selling_price is not None else curr_product.selling_price
        new_website_price = product.website_price if product.website_price is not None else curr_product.website_price

        if new_selling_price is not None and new_selling_price < new_cost_price:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Selling price cannot be less than cost price."
            )
        if new_website_price is not None and new_website_price > 0 and new_website_price < new_cost_price:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Website price cannot be less than cost price."
            )

        current_min = repository.minimum_price_repository.get_current_for_product(db, product_id)
        current_min_value = current_min.minimum_price if current_min else None
        min_price_changed = product.minimum_selling_price is not None and (
            current_min_value is None or float(current_min_value) != float(product.minimum_selling_price)
        )
        cost_changed = (
            product.cost_price is not None
            and float(product.cost_price) != float(curr_product.cost_price or 0)
        )
        # The minimum price must hold against the *new* cost price too, not
        # only when the minimum itself is edited; otherwise raising the cost
        # silently leaves a minimum below cost. Only enforced when one of the
        # two is actually changing, so a product with older out-of-rule data
        # can still be saved for unrelated edits (e.g. its description).
        selling_changed = product.selling_price is not None and (
            curr_product.selling_price is None or float(product.selling_price) != float(curr_product.selling_price)
        )
        if cost_changed or min_price_changed or selling_changed:
            effective_min = product.minimum_selling_price if product.minimum_selling_price is not None else current_min_value
            _validate_minimum_price(effective_min, new_cost_price, new_selling_price)

        # website_active needs a website price (checked when either field is part of this save).
        submitted = product.model_fields_set
        if ("website_active" in submitted or "website_price" in submitted):
            new_site_active = product.website_active if product.website_active is not None else curr_product.website_active
            if new_site_active and not new_website_price:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Website price is required when the product is active on the website.",
                )
        # Only a *changed* category/brand has to be active: an existing assignment to a
        # since-deactivated one must not block unrelated edits. Making the product active
        # checks the current ones too: an active product can't sit in an inactive category/brand.
        activating = bool(product.active) and not curr_product.active

        def _to_check(new_id, current_id):
            return (new_id or current_id) if activating or new_id not in (None, current_id) else None

        _require_active_refs(
            db,
            _to_check(product.category_id, curr_product.category_id),
            _to_check(product.items_brand_id, curr_product.items_brand_id),
            product.product_type_id if product.product_type_id not in (None, curr_product.product_type_id) else None,
            product.hs_code_id if product.hs_code_id not in (None, curr_product.hs_code_id) else None,
        )

        submitted_fields = product.model_dump(exclude_unset=True, exclude=schemas.NON_COLUMN_UPDATE_FIELDS)
        before_values = {field: getattr(curr_product, field) for field in submitted_fields}
        if min_price_changed:
            submitted_fields["minimum_selling_price"] = product.minimum_selling_price
            before_values["minimum_selling_price"] = current_min_value

        # Product fields, minimum price history row and audit row commit together.
        try:
            updated_product = repository.product_repository.update(db, product_id, product, user_id)
            if min_price_changed:
                repository.minimum_price_repository.create(
                    db, product_id, product.minimum_selling_price, commit=False
                )
                # The minimum price lives in its own table, so a save that
                # changes only it wouldn't touch the product row, and
                # updated_at (what the stale check compares) wouldn't move.
                # Then another editor's older form could silently revert it.
                _touch(updated_product)
            website_changed = product.website_price is not None and product.website_price != curr_product.website_price
            if cost_changed or selling_changed or min_price_changed or website_changed:
                _sync_default_tier(db, product_id, new_cost_price, new_selling_price, new_website_price,
                                   product.minimum_selling_price if min_price_changed else current_min_value, user_id)
            if "material_id" in before_values and before_values["material_id"] != updated_product.material_id:
                # Production makes it as its item from now on, so its approved BOM has to be that item's
                from app.modules.manufacturing.structure_bom import sync_structure_bom
                sync_structure_bom(db, product_id, user_id)
            changes = diff_changes(before_values, submitted_fields)
            if changes:
                log_audit(
                    db,
                    user_id=user_id or 0,
                    action="update",
                    entity_type="product",
                    entity_id=updated_product.id,
                    changes=changes,
                )
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise _duplicate_error(exc, PRODUCT_UNIQUE_MESSAGES, "A product with this name already exists.")

        db.refresh(updated_product)
        _attach_user_names(db, [updated_product])
        _attach_minimum_prices(db, [updated_product])
        _attach_preferred_suppliers(db, [updated_product])
        return updated_product

    def _set_image(self, db: Session, product_id: int, new_path: Optional[str], user_id: Optional[int]) -> schemas.Product:
        """Shared by upload/remove. Three deliberate choices:

        - Row lock: two concurrent uploads serialize, so the second one sees
          (and deletes) the first one's file instead of orphaning it.
        - Direct UPDATE statement, not an ORM attribute change: that skips
          the before_flush hook, so updated_at does NOT move. The product form
          never writes image_url, so an image change can't be lost by a form
          save — and bumping updated_at would make every open edit form fail
          its stale check (a false conflict) just because someone uploaded.
        - Audit row, so the change still shows in Activity History."""
        from app.common.file_storage import delete_file

        product = _lock_row(db, models.Product, product_id)
        if not product:
            db.rollback()
            # The upload endpoint saved the file before calling us.
            if new_path:
                delete_file(new_path)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product with id {product_id} not found"
            )
        old_path = product.image_url
        db.query(models.Product).filter(models.Product.id == product_id).update(
            # updated_at = itself: an explicit value suppresses the column's
            # onupdate default, which would otherwise still fire here.
            {"image_url": new_path, "updated_at": models.Product.updated_at},
            synchronize_session=False,
        )
        changes = diff_changes({"image_url": old_path}, {"image_url": new_path})
        if changes:
            log_audit(
                db,
                user_id=user_id or 0,
                action="update",
                entity_type="product",
                entity_id=product_id,
                changes=changes,
            )
        db.commit()
        db.refresh(product)
        # Only clean up files this uploader saved — a pasted external URL
        # (the old free-text behavior) isn't ours to delete.
        if old_path and old_path != new_path and not old_path.startswith("http"):
            delete_file(old_path)
        _attach_user_names(db, [product])
        _attach_minimum_prices(db, [product])
        _attach_preferred_suppliers(db, [product])
        return product

    def update_image(self, db: Session, product_id: int, relative_path: str, user_id: Optional[int] = None) -> schemas.Product:
        return self._set_image(db, product_id, relative_path, user_id)

    def remove_image(self, db: Session, product_id: int, user_id: Optional[int] = None) -> schemas.Product:
        return self._set_image(db, product_id, None, user_id)

class CategoryService:
    def get_category(self, db: Session, category_id: int) -> schemas.Category:
        category = repository.category_repository.get_by_id(db, category_id)
        if not category:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Category with id {category_id} not found"
            )
        _attach_user_names(db, [category])
        return category

    def get_all_categories(self, db: Session, skip: int = 0, limit: int = 100, active_only: bool = False) -> List[schemas.Category]:
        categories = repository.category_repository.get_all(db, skip, limit, active_only)
        _attach_user_names(db, categories)
        return categories

    def categories_page(self, db: Session, page: int, size: int, **filters) -> dict:
        rows, total = repository.categories_page(db, page=page, size=size, **filters)
        _attach_user_names(db, rows)
        return {"items": rows, "total": total, "page": page, "size": size, "pages": -(-total // size)}

    def create_category(self, db: Session, category: schemas.CategoryCreate, user_id: int) -> schemas.Category:
        # category_code is generated server-side (CategoryRepository.create),
        # so there's no user-supplied code to pre-check for a duplicate here.
        existing_name = repository.category_repository.get_by_name(db, category.name)
        if existing_name:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Category with name '{category.name}' already exists"
            )
        try:
            created = repository.category_repository.create(db, category, user_id)
            log_audit(
                db,
                user_id=user_id or 0,
                action="create",
                entity_type="category",
                entity_id=created.id,
                changes={"name": created.name, "category_code": created.category_code},
            )
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise _duplicate_error(
                exc, CATEGORY_UNIQUE_MESSAGES,
                f"Category with name '{category.name}' already exists",
            )
        db.refresh(created)
        _attach_user_names(db, [created])
        return created

    def update_category(self, db: Session, category_id: int, category: schemas.CategoryUpdate, user_id: int) -> schemas.Category:
        curr_category = _lock_row(db, models.Category, category_id)
        if not curr_category:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Category with id {category_id} not found"
            )
        ensure_not_stale(curr_category.updated_at, category.expected_updated_at, f"Category '{curr_category.name}'", category.expected_version)
        if category.name:
            existing_name = repository.category_repository.get_by_name(db, category.name)
            if existing_name and existing_name.id != category_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Category with name '{category.name}' already exists"
                )

        if category.active is False and curr_category.active:
            _refuse_if_in_use(db, models.Product.category_id == category_id, "category")

        submitted_fields = category.model_dump(exclude_unset=True, exclude=schemas.NON_COLUMN_UPDATE_FIELDS)
        before_values = {field: getattr(curr_category, field) for field in submitted_fields}

        try:
            updated_category = repository.category_repository.update(db, category_id, category, user_id)
            changes = diff_changes(before_values, submitted_fields)
            if changes:
                log_audit(
                    db,
                    user_id=user_id or 0,
                    action="update",
                    entity_type="category",
                    entity_id=updated_category.id,
                    changes=changes,
                )
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise _duplicate_error(exc, CATEGORY_UNIQUE_MESSAGES, "A category with this name or code already exists.")

        db.refresh(updated_category)
        _attach_user_names(db, [updated_category])
        return updated_category

class BrandService:
    def get_brand(self, db: Session, brand_id: int) -> schemas.Brand:
        brand = repository.brand_repository.get_by_id(db, brand_id)
        if not brand:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Brand with id {brand_id} not found"
            )
        _attach_user_names(db, [brand])
        return brand

    def get_all_brands(self, db: Session, skip: int = 0, limit: int = 100, active_only: bool = False) -> List[schemas.Brand]:
        brands = repository.brand_repository.get_all(db, skip, limit, active_only)
        _attach_user_names(db, brands)
        return brands

    def brands_page(self, db: Session, page: int, size: int, **filters) -> dict:
        rows, total = repository.brands_page(db, page=page, size=size, **filters)
        _attach_user_names(db, rows)
        return {"items": rows, "total": total, "page": page, "size": size, "pages": -(-total // size)}

    def create_brand(self, db: Session, brand: schemas.BrandCreate, user_id: Optional[int] = None) -> schemas.Brand:
        # brand_code is generated server-side (BrandRepository.create), so
        # there's no user-supplied code to pre-check for a duplicate here.
        existing_name = repository.brand_repository.get_by_name(db, brand.brand_name)
        if existing_name:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Brand with name '{brand.brand_name}' already exists"
            )
        try:
            created = repository.brand_repository.create(db, brand)
            log_audit(
                db,
                user_id=user_id or 0,
                action="create",
                entity_type="brand",
                entity_id=created.id,
                changes={"brand_name": created.brand_name, "brand_code": created.brand_code},
            )
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise _duplicate_error(
                exc, BRAND_UNIQUE_MESSAGES,
                f"Brand with name '{brand.brand_name}' already exists",
            )
        db.refresh(created)
        _attach_user_names(db, [created])
        return created

    def update_brand(self, db: Session, brand_id: int, brand: schemas.BrandUpdate, user_id: Optional[int] = None) -> schemas.Brand:
        curr_brand = _lock_row(db, models.ItemsBrand, brand_id)
        if not curr_brand:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Brand with id {brand_id} not found"
            )
        ensure_not_stale(curr_brand.updated_at, brand.expected_updated_at, f"Brand '{curr_brand.brand_name}'", brand.expected_version)
        if brand.brand_name:
            existing_name = repository.brand_repository.get_by_name(db, brand.brand_name)
            if existing_name and existing_name.id != brand_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Brand with name '{brand.brand_name}' already exists"
                )

        if brand.active is False and curr_brand.active:
            _refuse_if_in_use(db, models.Product.items_brand_id == brand_id, "brand")

        submitted_fields = brand.model_dump(exclude_unset=True, exclude=schemas.NON_COLUMN_UPDATE_FIELDS)
        before_values = {field: getattr(curr_brand, field) for field in submitted_fields}

        try:
            updated_brand = repository.brand_repository.update(db, brand_id, brand)
            changes = diff_changes(before_values, submitted_fields)
            if changes:
                log_audit(
                    db,
                    user_id=user_id or 0,
                    action="update",
                    entity_type="brand",
                    entity_id=updated_brand.id,
                    changes=changes,
                )
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise _duplicate_error(exc, BRAND_UNIQUE_MESSAGES, "A brand with this name or code already exists.")

        db.refresh(updated_brand)
        _attach_user_names(db, [updated_brand])
        return updated_brand

product_service = ProductService()
category_service = CategoryService()
brand_service = BrandService()

class MinimumPriceService:
    def get_product_price_history(self, db: Session, product_id: int) -> List[schemas.MinimumPrice]:
        product = repository.product_repository.get_by_id(db, product_id)
        if not product:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product with id {product_id} not found"
            )
        return repository.minimum_price_repository.get_by_product_id(db, product_id)
    
    def get_current_minimum_price(self, db: Session, product_id: int) -> Optional[schemas.MinimumPrice]:
        product = repository.product_repository.get_by_id(db, product_id)
        if not product:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product with id {product_id} not found"
            )
        return repository.minimum_price_repository.get_current_for_product(db, product_id)
    
    def set_minimum_price(self, db: Session, product_id: int, minimum_price: float) -> schemas.MinimumPrice:
        # Locked so a concurrent product save can't raise cost_price between
        # this check and the insert (leaving the minimum below cost).
        product = _lock_row(db, models.Product, product_id)
        if not product:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product with id {product_id} not found"
            )

        _validate_minimum_price(minimum_price, product.cost_price, product.selling_price)

        price = repository.minimum_price_repository.create(db, product_id, minimum_price, commit=False)
        _touch(product)  # see update_product: keeps the stale check meaningful
        db.commit()
        db.refresh(price)
        return price
    
    def delete_minimum_price(self, db: Session, price_id: int) -> dict:
        price = repository.minimum_price_repository.get_by_id(db, price_id)
        if not price:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Minimum price with id {price_id} not found"
            )
        # Deleting the latest row changes the product's current minimum, so
        # it's a product change: lock (serialize with product saves) and bump
        # updated_at (so open edit forms detect it).
        product = _lock_row(db, models.Product, price.product_id)
        db.delete(price)
        if product:
            _touch(product)
        db.commit()
        return {"message": "Minimum price deleted successfully"}

minimum_price_service = MinimumPriceService()
