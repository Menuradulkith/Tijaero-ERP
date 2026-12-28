"""Product BOM Structure: a tree of BOMs. The root BOM is the finished (packed) product; each BOM under it
is a stage made for the BOM above (Packing <- Sewing <- Cutting) and lists the Item Catalog materials it uses. Kept on the product page; approving it makes the
BOM that production orders use (manufacturing/structure_bom.py). Draft -> pending
(waiting for approval) -> confirmed (approved, locked) or rejected."""
from sqlalchemy import (
    CheckConstraint, Column, DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import relationship

from app.common.base_models import AuditMixin
from app.db.base import Base


class ProductBomStructure(Base, AuditMixin):
    __tablename__ = "product_bom_structures"
    __table_args__ = (
        CheckConstraint("status IN ('draft', 'pending', 'confirmed', 'rejected')", name="ck_product_bom_structures_status"),
    )

    id = Column(Integer, primary_key=True, index=True)
    product_id = Column(Integer, ForeignKey("products.id", ondelete="CASCADE"), nullable=False, unique=True)
    status = Column(String(20), nullable=False, server_default="draft", default="draft")
    notes = Column(Text)
    # The latest submission for approval and its row in the central approvals table
    submitted_by = Column(Integer, nullable=True)
    submitted_at = Column(DateTime, nullable=True)
    approval_id = Column(Integer, ForeignKey("approvals.id", ondelete="SET NULL"), nullable=True, index=True)
    # confirmed = approved: who approved it
    confirmed_by = Column(Integer, nullable=True)
    confirmed_at = Column(DateTime, nullable=True)
    # The latest rejection; kept after the structure is edited back to draft so the reason stays visible.
    rejected_by = Column(Integer, nullable=True)
    rejected_at = Column(DateTime, nullable=True)
    reject_reason = Column(Text)

    product = relationship("Product")
    steps = relationship(
        "ProductBomStep", back_populates="structure", cascade="all, delete-orphan",
        order_by="ProductBomStep.sort_order",
    )

    @property
    def product_code(self):
        """The number printed on the BOM document."""
        return self.product.item_code


class ProductBomStep(Base, AuditMixin):
    """One BOM of the tree = one stage / routing operation. Saved parents first (sort_order); a BOM is made
    after the BOMs under it."""
    __tablename__ = "product_bom_steps"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_product_bom_steps_quantity"),
        CheckConstraint("minutes_per_unit IS NULL OR minutes_per_unit >= 0", name="ck_product_bom_steps_minutes"),
        CheckConstraint("setup_minutes IS NULL OR setup_minutes >= 0", name="ck_product_bom_steps_setup"),
        CheckConstraint("move_minutes IS NULL OR move_minutes >= 0", name="ck_product_bom_steps_move"),
        CheckConstraint("workers IS NULL OR workers >= 1", name="ck_product_bom_steps_workers"),
        CheckConstraint("outside_unit_cost IS NULL OR outside_unit_cost >= 0",
                        name="ck_product_bom_steps_outside_cost"),
    )

    id = Column(Integer, primary_key=True, index=True)
    structure_id = Column(
        Integer, ForeignKey("product_bom_structures.id", ondelete="CASCADE"), nullable=False, index=True,
    )
    # The BOM this one is made for (s153); NULL = the root BOM
    parent_id = Column(Integer, ForeignKey("product_bom_steps.id", ondelete="CASCADE"), nullable=True, index=True)
    # How many of this BOM go into one of its parent (always 1 on the root)
    quantity = Column(Numeric(18, 4), nullable=False, server_default="1", default=1)
    sort_order = Column(Integer, nullable=False, server_default="0")
    name = Column(String(150), nullable=False)
    # Free-text area kept from before routing; the work center is the routing's resource.
    work_area = Column(String(150))
    # Run time per unit of the finished product
    minutes_per_unit = Column(Numeric(10, 2))
    instructions = Column(Text)
    # Routing (s150): Manufacturing work center, setup per batch, crew size, move/wait after the step
    work_center_id = Column(Integer, ForeignKey("mfg_work_centers.id", ondelete="SET NULL"), nullable=True,
                            index=True)
    setup_minutes = Column(Numeric(10, 2))
    move_minutes = Column(Numeric(10, 2))
    workers = Column(Integer)
    # Outside work centers only: what the subcontractor charges per unit
    outside_unit_cost = Column(Numeric(14, 2))

    structure = relationship("ProductBomStructure", back_populates="steps")
    parent = relationship("ProductBomStep", remote_side=[id])
    work_center = relationship("MfgWorkCenter", lazy="joined")
    materials = relationship(
        "ProductBomMaterial", back_populates="step", cascade="all, delete-orphan",
        order_by="ProductBomMaterial.sort_order",
    )


class ProductBomMaterial(Base, AuditMixin):
    __tablename__ = "product_bom_materials"
    __table_args__ = (
        UniqueConstraint("step_id", "material_id", name="uq_product_bom_materials_step_item"),
        CheckConstraint("quantity > 0", name="ck_product_bom_materials_quantity"),
        CheckConstraint("scrap_pct >= 0 AND scrap_pct < 100", name="ck_product_bom_materials_scrap"),
    )

    id = Column(Integer, primary_key=True, index=True)
    step_id = Column(Integer, ForeignKey("product_bom_steps.id", ondelete="CASCADE"), nullable=False, index=True)
    material_id = Column(Integer, ForeignKey("materials.id"), nullable=False, index=True)
    # Snapshot of the item when the line was saved, so a confirmed structure reads the same later.
    item_code = Column(String(255), nullable=False)
    item_name = Column(String(255), nullable=False)
    category_id = Column(Integer, nullable=True)
    category_name = Column(String(255))
    unit_of_measure = Column(String(20))
    # Per one of its BOM (one unit of the product on the root BOM)
    quantity = Column(Numeric(18, 4), nullable=False)
    scrap_pct = Column(Numeric(5, 2), nullable=False, server_default="0", default=0)
    notes = Column(Text)
    sort_order = Column(Integer, nullable=False, server_default="0")

    step = relationship("ProductBomStep", back_populates="materials")
