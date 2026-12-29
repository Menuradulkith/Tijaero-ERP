"""The BOM production uses, made from a product's approved BOM Structure.

People keep one BOM per product, the BOM Structure in Product Catalogs. Orders and MRP read the flat
``mfg_boms`` rows, so approving a structure writes one: its items per finished product and its stages
as operations in working order. An approved structure is locked for good, so the copy cannot go stale.
"""
from decimal import Decimal
from typing import List, Optional, Tuple

from sqlalchemy.orm import Session

from app.common.audit import log_audit
from app.common.enums import BOMStatus
from app.core.concurrency import next_document_number
from app.modules.manufacturing import models as m
from app.modules.manufacturing.items import item_standard_cost, made_key, product_standard_cost
from app.modules.manufacturing.service import BOMService
from app.modules.materials.models import Material
from app.modules.products.bom_structure_models import ProductBomStep, ProductBomStructure
from app.modules.products.models import Product

D = Decimal
# mfg_bom_items.quantity keeps 4 decimals
STEP = D("0.0001")


def _working_order(structure: ProductBomStructure) -> List[Tuple[ProductBomStep, Decimal]]:
    """(stage, how many of it one product needs); a stage comes after the stages under it."""
    children: dict = {}
    for step in structure.steps:
        children.setdefault(step.parent_id, []).append(step)
    out: List[Tuple[ProductBomStep, Decimal]] = []

    def visit(parent_id: Optional[int], per_product: Decimal) -> None:
        for step in children.get(parent_id, []):
            needed = per_product * (D(str(step.quantity)) if step.parent_id else 1)
            visit(step.id, needed)
            out.append((step, needed))

    visit(None, D(1))
    return out


def _items(stages, user_id: int) -> List[m.MfgBOMItem]:
    """One line per item. Older structures may use an item in several stages: the quantities add up, with
    the scrap % that keeps the total need the same."""
    totals: dict = {}
    for step, per_product in stages:
        for x in step.materials:
            net = D(str(x.quantity)) * per_product
            row = totals.setdefault(x.material_id, {"net": D(0), "gross": D(0), "notes": []})
            row["net"] += net
            row["gross"] += net * (1 + D(str(x.scrap_pct or 0)) / 100)
            if x.notes:
                row["notes"].append(x.notes)
    return [m.MfgBOMItem(
        sequence=n * 10, material_id=mid, quantity=max(row["net"].quantize(STEP), STEP),
        scrap_pct=((row["gross"] / row["net"] - 1) * 100).quantize(D("0.01")),
        remark="; ".join(row["notes"])[:255] or None, created_by=user_id, updated_by=user_id,
    ) for n, (mid, row) in enumerate(totals.items(), start=1)]


def _operations(stages, user_id: int) -> List[m.MfgBOMOperation]:
    """Stages with a work center. Only structures approved before it was required have one without."""
    routed = [step for step, _ in stages if step.work_center_id]
    return [m.MfgBOMOperation(
        sequence=n * 10, name=step.name, work_center_id=step.work_center_id, setup_minutes=step.setup_minutes or 0,
        run_minutes=step.minutes_per_unit or 0, description=step.instructions,
        outside_unit_cost=step.outside_unit_cost or 0, created_by=user_id, updated_by=user_id,
    ) for n, step in enumerate(routed, start=1)]


def sync_structure_bom(db: Session, product_id: int, user_id: int) -> Optional[m.MfgBOM]:
    """Make sure the product's approved BOM Structure has its production BOM, as the default one of what
    the product is made as (its item, else itself). Safe to call again; the caller commits.
    None = nothing to produce from (not approved, no items, or a service)."""
    db.flush()
    product = db.query(Product).filter(Product.id == product_id).first()
    structure = (db.query(ProductBomStructure)
                 .filter(ProductBomStructure.product_id == product_id, ProductBomStructure.status == "confirmed").first())
    if structure is None or product.item_type == "service":
        return None
    stages = _working_order(structure)
    items = _items(stages, user_id)
    if not items:
        return None
    made = made_key(m.MfgBOM, product.material_id, product.id)
    existing = db.query(m.MfgBOM).filter(made, m.MfgBOM.structure_id == structure.id).first()
    if existing:
        return existing

    db.query(m.MfgBOM).filter(made).update({m.MfgBOM.is_default: False}, synchronize_session="fetch")
    bom = m.MfgBOM(
        bom_no=next_document_number(db, m.MfgBOM.bom_no, "BOM-", 6), structure_id=structure.id,
        material_id=product.material_id, product_id=None if product.material_id else product.id,
        version=f"BS-{structure.id}", output_quantity=1, status=BOMStatus.ACTIVE, is_default=True,
        overproduction_pct=0, description=structure.notes, items=items, operations=_operations(stages, user_id),
        created_by=user_id, updated_by=user_id,
    )
    service = BOMService(db)
    service.check_loop(bom)
    db.add(bom)
    db.flush()
    log_audit(db, user_id, "create", "bom", bom.id, {"bom_no": bom.bom_no, "structure_id": structure.id,
                                                     "material_id": bom.material_id, "product_id": bom.product_id})
    service.batch_tracking_for_first_bom(bom, user_id)
    # Output enters stock at the standard cost: a new product without one starts at its BOM's cost.
    item = db.get(Material, product.material_id) if product.material_id else None
    if (item_standard_cost(db, item) if item else product_standard_cost(product)) <= 0:
        bom = service.get(bom.id)
        unit_cost = service.rollup(bom)["unit_cost"]
        if unit_cost > 0:
            service.set_standard_cost(bom, unit_cost, user_id)
    return bom
