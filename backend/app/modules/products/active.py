"""When a product is active, and the rule every document shares: an inactive product cannot be used.

A product becomes active when its Design Brief, Design Detail and BOM Structure are all confirmed.
"""
from typing import Iterable, List, Optional

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.common.audit import diff_changes, log_audit
from app.modules.products.models import Product


def unconfirmed_design_tabs(db: Session, product_id: int) -> List[str]:
    """Names of the product's design tabs that are not confirmed yet."""
    from app.modules.products.bom_structure_models import ProductBomStructure
    from app.modules.products.design_brief_models import ProductDesignBrief
    from app.modules.products.design_detail_models import ProductDesignDetail

    return [
        label
        for model, label in (
            (ProductDesignBrief, "Design Brief"),
            (ProductDesignDetail, "Design Detail"),
            (ProductBomStructure, "BOM Structure"),
        )
        if not db.query(model.id).filter(model.product_id == product_id, model.status == "confirmed").first()
    ]


def activate_if_complete(db: Session, product_id: int, user_id: int) -> None:
    """Called when a design tab is confirmed: the last one makes the product active. The caller holds
    the product's row lock (so two confirms cannot miss each other) and commits. With an inactive
    category or brand the product stays inactive; activating it on General then says why."""
    db.flush()
    product = db.query(Product).filter(Product.id == product_id).first()
    if product.active or unconfirmed_design_tabs(db, product_id):
        return
    from app.modules.products.models import Category, ItemsBrand
    from app.modules.products.service import _share_locked

    refs = (_share_locked(db, Category, product.category_id), _share_locked(db, ItemsBrand, product.items_brand_id))
    if any(ref is not None and not ref.active for ref in refs):
        return
    product.active = True
    product.updated_by = user_id
    log_audit(
        db,
        user_id=user_id or 0,
        action="update",
        entity_type="product",
        entity_id=product_id,
        changes=diff_changes({"active": False}, {"active": True}),
    )


def ensure_products_active(db: Session, product_ids: Iterable[Optional[int]], action: str) -> None:
    """400 naming the inactive products among these ids (unknown ids and None are left to the caller)."""
    ids = {pid for pid in product_ids if pid}
    if not ids:
        return
    names = [
        name
        for (name,) in db.query(Product.name)
        .filter(Product.id.in_(ids), Product.active.is_(False))
        .order_by(Product.name)
    ]
    if names:
        listed = ", ".join(f"'{n}'" for n in names)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Product {listed} is inactive. Activate it before {action}."
            if len(names) == 1
            else f"These products are inactive: {listed}. Activate them before {action}.",
        )
