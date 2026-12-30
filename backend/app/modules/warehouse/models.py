from app.db.base import Base
from sqlalchemy import (
    TIMESTAMP,
    Boolean,
    Column,
    Date,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
)
from sqlalchemy.orm import relationship
from app.common.base_models import AuditMixin


# Transfer Note Status Constants
class TransferNoteStatus:
    DRAFT = "draft"               # Saved, not submitted for approval yet
    PENDING = "pending"           # Submitted, waiting for approval
    APPROVED = "approved"         # Approved by manager
    DISPATCHED = "dispatched"     # Items sent out
    IN_TRANSIT = "in_transit"     # Items in transit
    PARTIALLY_RECEIVED = "partially_received"  # Some items received
    RECEIVED = "received"         # All items received
    REJECTED = "rejected"         # Transfer rejected
    CANCELLED = "cancelled"       # Transfer cancelled

class ItemTransferNote(Base, AuditMixin):
    __tablename__ = "item_transfer_note"

    id = Column(Integer, primary_key=True, index=True)
    item_transfer_note = Column(String(355), unique=True, nullable=False)
    remark = Column(Text)
    created_date = Column(Date, nullable=False)
    from_location_id = Column(
        Integer, ForeignKey("good_received_locations.id"), nullable=False
    )
    to_location_id = Column(
        Integer, ForeignKey("good_received_locations.id"), nullable=False
    )
    branch_code = Column(String(200), nullable=False)
    added_date = Column(TIMESTAMP, nullable=False)
    approval_id = Column(Integer, ForeignKey("approvals.id"))

    status = Column(String(50), nullable=False, default="pending")  # pending, approved, dispatched, in_transit, partially_received, received, rejected, cancelled
    sales_quote_id = Column(Integer, ForeignKey("sales_quotes.id"), nullable=True)  # Link to source quotation
    
    # Relationships
    from_location = relationship(
        "Locations",
        foreign_keys=[from_location_id],
        back_populates="item_transfer_notes_from",
    )
    to_location = relationship(
        "Locations",
        foreign_keys=[to_location_id],
        back_populates="item_transfer_notes_to",
    )
    approval = relationship("Approvals", back_populates="item_transfer_notes")
    items = relationship("ItemTransferNoteItems", back_populates="item_transfer_note")
    item_products = relationship(
        "ItemTransferNoteItemProduct", back_populates="item_transfer_note"
    )
    approved_records = relationship(
        "ItemTransferNoteApproved", back_populates="item_transfer_note"
    )
    receive_notes = relationship("ItemReceiveNote", back_populates="item_transfer_note")


class ItemTransferNoteItems(Base, AuditMixin):
    __tablename__ = "item_transfer_note_items"

    id = Column(Integer, primary_key=True, index=True)
    remark = Column(String(200))
    created_date = Column(TIMESTAMP, nullable=False)
    # NULL for item-only stock; material_id is the Item Catalog item moved.
    product_id = Column(Integer, ForeignKey("products.id"), nullable=True)
    material_id = Column(Integer, ForeignKey("materials.id"), nullable=True, index=True)
    barcode = Column(Text)
    # Batch/none-tracked lines carry a quantity instead of a barcode; approval
    # allocates them to (and splits off) a concrete sales_stock row.
    quantity = Column(Integer, nullable=False, default=1, server_default="1")
    sales_stock_id = Column(Integer, ForeignKey("sales_stock.id"), nullable=True)
    branch_code = Column(String(200), nullable=False)
    itemtransfernote_id = Column(
        Integer, ForeignKey("item_transfer_note.id"), nullable=False
    )
    item_recieved = Column(Boolean, nullable=False, default=False)

    # Relationships
    product = relationship("Product", back_populates="item_transfer_note_items")
    material = relationship("Material")
    item_transfer_note = relationship("ItemTransferNote", back_populates="items")


class ItemTransferNoteItemProduct(Base, AuditMixin):
    __tablename__ = "item_transfer_note_item_product"

    id = Column(Integer, primary_key=True, index=True)
    created_date = Column(TIMESTAMP, nullable=False)
    product_id = Column(Integer, ForeignKey("products.id"), nullable=True)
    material_id = Column(Integer, ForeignKey("materials.id"), nullable=True, index=True)
    itemtransfernote_id = Column(Integer, ForeignKey("item_transfer_note.id"))

    # Relationships
    product = relationship("Product", back_populates="item_transfer_note_item_products")
    material = relationship("Material")
    item_transfer_note = relationship(
        "ItemTransferNote", back_populates="item_products"
    )


class ItemTransferNoteApproved(Base, AuditMixin):
    __tablename__ = "item_transfer_note_approved"

    id = Column(Integer, primary_key=True, index=True)
    item_transfer_note_id = Column(Integer, ForeignKey("item_transfer_note.id"))
    approved_status = Column(SmallInteger, nullable=False, default=0)
    approval_note = Column(String(355))
    approved_user_id = Column(Integer, ForeignKey("accounts_user.id"))
    approved_date = Column(TIMESTAMP)

    # Relationships
    item_transfer_note = relationship(
        "ItemTransferNote", back_populates="approved_records"
    )
    approved_user = relationship("User", foreign_keys=[approved_user_id], viewonly=True)


class ItemReceiveNote(Base, AuditMixin):
    __tablename__ = "item_receive_note"

    id = Column(Integer, primary_key=True, index=True)
    item_transfer_note_id = Column(
        Integer, ForeignKey("item_transfer_note.id"), nullable=False, unique=True
    )
    received_approval_status = Column(SmallInteger, nullable=False, default=0)
    received_note = Column(String(355))
    recieved_user = Column(Integer)
    recieved_date = Column(TIMESTAMP)

    # Relationships
    item_transfer_note = relationship(
        "ItemTransferNote", back_populates="receive_notes"
    )

    @property
    def item_transfer_note_no(self):
        """The transfer note's own number (ITN-...), for display next to the receipt."""
        return self.item_transfer_note.item_transfer_note if self.item_transfer_note else None
