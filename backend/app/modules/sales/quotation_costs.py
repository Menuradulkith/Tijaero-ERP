"""Pre-cost of a product for quotations.

A quotation is priced before anything is made, so its cost is the planned one: the product's BOM rolled up at
today's prices, else the product's standard cost. Items are priced at their preferred supplier's price first,
the same as the BOM page shows. Each quotation line keeps the cost it was priced on (``sales_quote_items.unit_cost``).
Cost is for users with cost_price:view only: it is served by its own endpoints, never in the quotation itself.
"""
from decimal import Decimal
from typing import Dict, Iterable, Optional

from sqlalchemy.orm import Session

from app.modules.manufacturing.items import item_standard_cost, product_standard_cost
from app.modules.manufacturing.planning import default_boms, default_product_boms
from app.modules.manufacturing.service import BOMService
from app.modules.materials.models import Material
from app.modules.materials.repository import preferred_supplier_prices
from app.modules.products.models import Product


def quote_unit_costs(db: Session, product_ids: Iterable[int]) -> Dict[int, Optional[Decimal]]:
    """{product id: cost of one}, None when no cost is known. Unknown products are left out."""
    ids = {int(i) for i in product_ids if i}
    if not ids:
        return {}
    products = db.query(Product).filter(Product.id.in_(ids)).all()
    item_ids = {p.material_id for p in products if p.material_id}
    items = {x.id: x for x in db.query(Material).filter(Material.id.in_(item_ids)).all()} if item_ids else {}
    by_item = default_boms(db, item_ids)
    by_product = default_product_boms(db, [p.id for p in products if not p.material_id])
    service = BOMService(db)

    out: Dict[int, Optional[Decimal]] = {}
    for p in products:
        bom = by_item.get(p.material_id) if p.material_id else by_product.get(p.id)
        cost = Decimal(0)
        if bom is not None:
            supplier = {mid: Decimal(str(price)) for mid, (price, _) in
                        preferred_supplier_prices(db, {i.material_id for i in bom.items}).items() if price > 0}
            cost = service.rollup(bom, item_prices=supplier)["unit_cost"]
        if cost <= 0:
            cost = item_standard_cost(db, items[p.material_id]) if p.material_id in items else product_standard_cost(p)
        out[p.id] = cost if cost > 0 else None
    return out
