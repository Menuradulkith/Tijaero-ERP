"""Make the production BOM of every BOM Structure approved before 2026-12-28 (new approvals do it themselves).

Run once per database after migration s156, from backend/:  python scripts/sync_approved_boms.py
Safe to run again. Products it cannot do are listed and left as they are.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import app.main  # noqa: E402,F401  (registers every model)
from fastapi import HTTPException  # noqa: E402

from app.db.session import SessionLocal  # noqa: E402
from app.modules.manufacturing.structure_bom import sync_structure_bom  # noqa: E402
from app.modules.products.bom_structure_models import ProductBomStructure  # noqa: E402


def main() -> None:
    db = SessionLocal()
    try:
        rows = (db.query(ProductBomStructure.product_id, ProductBomStructure.confirmed_by)
                .filter(ProductBomStructure.status == "confirmed").order_by(ProductBomStructure.confirmed_at).all())
        for product_id, user_id in rows:
            try:
                bom = sync_structure_bom(db, product_id, user_id or 0)
                db.commit()
                print(f"product {product_id}: {bom.bom_no if bom else 'skipped (no items, or a service)'}")
            except HTTPException as exc:
                db.rollback()
                print(f"product {product_id}: NOT DONE - {exc.detail}")
        print(f"{len(rows)} approved BOM Structure(s) checked")
    finally:
        db.close()


if __name__ == "__main__":
    main()
