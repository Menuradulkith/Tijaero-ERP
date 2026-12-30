from typing import List, Optional
from datetime import datetime
from sqlalchemy.orm import Session, selectinload
from sqlalchemy import case, or_, func, text, Integer
from app.core import timezone as tz
from app.modules.customers.models import Customer, CustomerAddress
from app.modules.customers.enums import CustomerType
from app.modules.customers.schemas import CustomerCreate, CustomerUpdate

# Lists show every customer with its addresses, contacts and shipping agent: load them in extra queries, not per row.
_WITH_DETAILS = (selectinload(Customer.addresses).selectinload(CustomerAddress.contact), selectinload(Customer.shipping_agent))

class CustomerRepository:
    def get_next_customer_no(self, db: Session) -> str:
        """Next sequential display number for the Customers grid's first
        column (0001, 0002, ...). Advisory lock serializes concurrent
        creates, mirroring the PO-number generation pattern used elsewhere."""
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext('customer_no'))"))
        last_no = db.query(func.max(func.cast(Customer.customer_no, Integer))).scalar() or 0
        return f"{last_no + 1:04d}"


    def get_by_id(self, db: Session, customer_id: int) -> Optional[Customer]:
        return db.query(Customer).filter(Customer.id == customer_id).first()
    
    @staticmethod
    def _like(term: Optional[str]) -> Optional[str]:
        """Literal contains-pattern: % _ and \\ in the text are escaped."""
        t = (term or "").strip()
        if not t:
            return None
        return "%" + t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"

    def _filtered(self, db: Session, *, active=None, draft=None, pending=None, customer_type=None, agent_user_id=None, q=None):
        query = db.query(Customer)
        if active is not None:
            query = query.filter(Customer.active.is_(active), Customer.is_draft.is_(False))
        if draft is not None:
            query = query.filter(Customer.is_draft.is_(draft), Customer.approval_id.is_(None))
        if pending is not None:
            query = query.filter(Customer.approval_id.isnot(None) if pending else Customer.approval_id.is_(None))
        if customer_type:
            query = query.filter(Customer.customer_type == customer_type)
        if agent_user_id is not None:
            query = query.filter(Customer.agent_user_id == agent_user_id)
        pat = self._like(q)
        if pat:
            query = query.filter(or_(
                Customer.customer_name.ilike(pat, escape="\\"),
                Customer.company_name.ilike(pat, escape="\\"),
                Customer.email.ilike(pat, escape="\\"),
                Customer.mobile_contact_number.ilike(pat, escape="\\"),
                Customer.customer_no.ilike(pat, escape="\\"),
            ))
        return query

    def get_all(self, db: Session, skip: int = 0, limit: int = 100, active_only: bool = False, customer_type: Optional[str] = None) -> List[Customer]:
        query = self._filtered(db, active=True if active_only else None, customer_type=customer_type)
        # Stable order: without one a skip/limit window can repeat or miss rows.
        return query.options(*_WITH_DETAILS).order_by(Customer.id.desc()).offset(skip).limit(limit).all()

    def search(self, db: Session, query: str, skip: int = 0, limit: int = 100, customer_type: Optional[str] = None) -> List[Customer]:
        q = self._filtered(db, customer_type=customer_type, q=query)
        return q.options(*_WITH_DETAILS).order_by(Customer.id.desc()).offset(skip).limit(limit).all()

    SORTS = {
        "customer_no": (Customer.customer_no, False),
        "customer_name": (Customer.customer_name, True),
        "customer_type": (Customer.customer_type, False),
        "email": (Customer.email, True),
        "mobile_contact_number": (Customer.mobile_contact_number, False),
        "company_name": (Customer.company_name, True),
        "credit_days": (Customer.credit_days, False),
        "max_credit_limit": (Customer.max_credit_limit, False),
        "active": (case((Customer.approval_id.isnot(None), 2), (Customer.is_draft, 1), (Customer.active, 3), else_=0), False),
    }

    def get_page(self, db: Session, *, page: int, size: int, q=None, active=None, draft=None, pending=None, customer_type=None,
                 agent_user_id=None, sort_by=None, order="asc"):
        query = self._filtered(db, active=active, draft=draft, pending=pending, customer_type=customer_type, agent_user_id=agent_user_id, q=q)
        total = query.with_entities(func.count(Customer.id)).scalar() or 0
        col, text_sort = self.SORTS.get(sort_by or "customer_name") or self.SORTS["customer_name"]
        expr = func.lower(col) if text_sort else col
        expr = expr.desc() if order == "desc" else expr.asc()
        # No explicit sort: newest first.
        ordering = (expr, Customer.id) if sort_by else (Customer.id.desc(),)
        rows = query.options(*_WITH_DETAILS).order_by(*ordering).offset(page * size).limit(size).all()
        return rows, total

    def create(self, db: Session, customer: CustomerCreate, created_by: int) -> Customer:
        data = customer.model_dump(exclude={"addresses", "shipping_agent"})
        data["customer_type"] = CustomerType(data["customer_type"]).value
        data["active"] = False  # approval makes it active
        db_customer = Customer(
            **data,
            is_draft=True,
            initial_credit_amount=data["max_credit_limit"],
            left_credit_amount=data["max_credit_limit"],
            customer_no=self.get_next_customer_no(db),
            date_joined=tz.now(),
            created_by=created_by,
            updated_by=created_by
        )
        db.add(db_customer)
        db.flush()
        return db_customer
    
    def update(self, db: Session, customer_id: int, customer: CustomerUpdate, updated_by: int) -> Optional[Customer]:
        db_customer = self.get_by_id(db, customer_id)
        if not db_customer:
            return None
        
        update_data = customer.model_dump(exclude_unset=True, exclude={"expected_version", "addresses", "shipping_agent"})
        if update_data.get("customer_type") is not None:
            update_data["customer_type"] = CustomerType(update_data["customer_type"]).value
        for field, value in update_data.items():
            setattr(db_customer, field, value)
        db_customer.updated_by = updated_by
        db.flush()
        return db_customer
    
    def delete(self, db: Session, customer_id: int) -> bool:
        db_customer = self.get_by_id(db, customer_id)
        if not db_customer:
            return False
        db.delete(db_customer)
        db.commit()
        return True
    
    def count(self, db: Session) -> int:
        return db.query(Customer).count()

customer_repository = CustomerRepository()
