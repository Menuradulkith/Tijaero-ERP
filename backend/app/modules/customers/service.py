from typing import List, Optional
from sqlalchemy.orm import Session, joinedload, selectinload
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from app.common.concurrency import ensure_not_stale, integrity_error_detail, is_unique_violation
from fastapi import HTTPException, status
from datetime import datetime, date
from decimal import Decimal
from app.core import timezone as tz
from app.auth.rbac import Permissions
from app.common.audit import log_audit, diff_changes
from app.modules.customers import repository, schemas
from app.modules.customers.completeness import missing_tabs
from app.modules.customers.models import Customer, CustomerAddress, CustomerContactPerson, CustomerCuponCodes, CouponUsage, CustomerGiftVoucher, ShippingAgent, VoucherUsage
from app.modules.products.models import Product

# An agent is a user of the sales department: someone whose role lets them make quotations or sales orders.
# Only viewing is not enough, because finance and support roles can look at sales pages too.
SALES_AGENT_PERMISSIONS = (Permissions.QUOTATION_CREATE, Permissions.SALES_ORDER_CREATE)


class CustomerService:
    def _attach_user_names(self, db: Session, customers: List[Customer]) -> None:
        """Resolve created_by / updated_by / agent ids to display names, in one batched
        query, and stamp them (and whether its shipping agent is shared) onto each customer as dynamic attributes."""
        from app.auth.models import User

        agent_ids = {c.shipping_agent_id for c in customers if c.shipping_agent_id}
        shared = {
            row[0] for row in db.query(Customer.shipping_agent_id).filter(Customer.shipping_agent_id.in_(agent_ids))
            .group_by(Customer.shipping_agent_id).having(func.count(Customer.id) > 1)
        } if agent_ids else set()
        for c in customers:
            c.shipping_agent_shared = c.shipping_agent_id in shared

        user_ids = {
            uid for c in customers for uid in (c.created_by, c.updated_by, c.submitted_by, c.agent_user_id) if uid
        }
        if not user_ids:
            for c in customers:
                c.created_by_name = None
                c.updated_by_name = None
                c.submitted_by_name = None
                c.agent_name = None
            return

        users = db.query(User).filter(User.id.in_(user_ids)).all()
        name_map = {
            u.id: (f"{u.first_name or ''} {u.last_name or ''}".strip() or u.username)
            for u in users
        }
        for c in customers:
            c.created_by_name = name_map.get(c.created_by)
            c.updated_by_name = name_map.get(c.updated_by)
            c.submitted_by_name = name_map.get(c.submitted_by)
            c.agent_name = name_map.get(c.agent_user_id)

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

    @staticmethod
    def sales_agents(db: Session, user_id: Optional[int] = None) -> List[schemas.CustomerAgent]:
        """Active users who can be a customer's agent (or just that one user)."""
        from sqlalchemy import and_, or_

        from app.auth.models import Group, Permission, User

        granted = or_(*(and_(Permission.resource == r, Permission.action == a) for r, a in SALES_AGENT_PERMISSIONS))
        q = db.query(User).filter(
            User.is_active.is_(True),
            or_(User.permissions.any(granted), User.groups.any(Group.permissions.any(granted))),
        )
        if user_id is not None:
            q = q.filter(User.id == user_id)
        return [
            schemas.CustomerAgent(id=u.id, name=f"{u.first_name or ''} {u.last_name or ''}".strip() or u.username)
            for u in q.order_by(User.first_name, User.last_name, User.id)
        ]

    def _check_references(self, db: Session, values: dict) -> None:
        """Country ids must exist; currency must be a configured active currency; the agent must be a sales user."""
        from app.modules.common.models import Country
        from app.modules.settings.models import Currency

        for cid in {values.get("country_id"), *(a.get("country_id") for a in values.get("addresses") or [])} - {None}:
            if not db.query(Country.id).filter(Country.id == cid).first():
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown country (id {cid})")
        if values.get("agent_user_id") and not self.sales_agents(db, values["agent_user_id"]):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The agent must be an active user who can create quotations or sales orders.",
            )
        if values.get("shipping_agent_id") and not db.get(ShippingAgent, values["shipping_agent_id"]):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This shipping agent no longer exists. Refresh and pick again.")
        code = values.get("default_currency")
        if code and not db.query(Currency.id).filter(Currency.code == code, Currency.is_active.is_(True)).first():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Currency '{code}' is not a configured, active currency.")

    @staticmethod
    def shipping_agents(db: Session) -> List[ShippingAgent]:
        return db.query(ShippingAgent).order_by(func.lower(ShippingAgent.name), ShippingAgent.id).all()

    def _save_shipping_agent(self, db: Session, customer: Customer, item: schemas.ShippingAgentInput, user_id: int) -> None:
        """Create the entered shipping agent and link it, or correct the one only this customer uses."""
        taken = db.query(ShippingAgent.id).filter(
            func.lower(func.btrim(ShippingAgent.name)) == item.name.lower(),
            func.lower(func.btrim(func.coalesce(ShippingAgent.company, ""))) == (item.company or "").lower(),
            ShippingAgent.id != (item.id or 0),
        ).first()
        if taken:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Shipping agent '{item.name}' already exists. Turn on Select Existing Agent and pick it.",
            )
        if item.id:
            agent = customer.shipping_agent
            if agent is None or agent.id != item.id:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This shipping agent is not linked to the customer. Refresh and try again.")
            if db.query(Customer.id).filter(Customer.shipping_agent_id == agent.id, Customer.id != customer.id).first():
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Shipping agent '{agent.name}' is also used by other customers, so it cannot be changed here.")
        else:
            agent = ShippingAgent(created_by=user_id)
            customer.shipping_agent = agent
        self._set(agent, item.model_dump(exclude={"id"}), user_id)
        db.flush()

    @staticmethod
    def _check_contact_details(values: dict) -> None:
        """Every number of a customer is different; contact person details need the person's name."""
        from app.common.validators import normalize_phone_number

        def _norm(value):
            try:
                return normalize_phone_number(value)
            except ValueError:  # legacy value in an old format: compare as typed
                return str(value).strip() or None

        numbers = [n for n in map(_norm, [values.get("mobile_contact_number"), *(values.get("extra_contact_numbers") or [])]) if n]
        if len(numbers) != len(set(numbers)):
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Each contact number can be entered only once")
        if not values.get("contact_person_name") and any(values.get(f) for f in schemas.CONTACT_PERSON_FIELDS):
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Enter the contact person's name")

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
        if "uq_shipping_agents_name_company" in raw:
            return HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This shipping agent already exists. Turn on Select Existing Agent and pick it.")
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=integrity_error_detail(exc))

    def create_customer(self, db: Session, customer: schemas.CustomerCreate, user_id: int) -> Customer:
        values = customer.model_dump()
        self._check_contact_details(values)
        self._check_references(db, values)
        self._check_unique(db, values)
        try:
            created = repository.customer_repository.create(db, customer, user_id)
            self._save_addresses(db, created, customer.addresses or [], user_id)
            if customer.shipping_agent:
                self._save_shipping_agent(db, created, customer.shipping_agent, user_id)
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
        db.refresh(created)
        self._attach_user_names(db, [created])
        return created

    @staticmethod
    def _address_log(customer: Customer) -> dict:
        """The addresses and their contacts as readable text, for the activity history."""
        primary = customer.primary_address
        log = {"primary_address": primary.address_type if primary else None}
        for a in customer.addresses:
            log[f"{a.address_type}_address"] = ", ".join([*a.lines, *([a.country.name] if a.country else [])])
            c = a.contact
            log[f"{a.address_type}_contact"] = " ".join(filter(None, [
                c.title, c.full_name, f"({c.designation})" if c.designation else None, c.phone, c.email,
            ])) if c else None
        return log

    @staticmethod
    def _shipping_agent_log(customer: Customer) -> Optional[str]:
        a = customer.shipping_agent
        return ", ".join(filter(None, [a.label, a.phone, a.email, a.address])) if a else None

    def _save_addresses(self, db: Session, customer: Customer, items: List[schemas.CustomerAddressInput], user_id: int) -> None:
        """Make the customer's addresses and contacts equal to `items` (matched by address type).
        The caller holds the customer's row lock."""
        kinds = [item.address_type.value for item in items]
        # The primary address stays the one it was unless another was chosen; without one it is the first.
        before = next((a.address_type for a in customer.addresses if a.is_primary), None)
        primary = next((item.address_type.value for item in items if item.is_primary), None) or (before if before in kinds else kinds[0] if kinds else None)
        by_type = {a.address_type: a for a in customer.addresses}
        for kind, address in by_type.items():
            if kind not in kinds:
                customer.addresses.remove(address)
            elif address.is_primary and kind != primary:
                address.is_primary = False
        db.flush()  # one primary per customer is a unique index: free it before another row takes it

        for item in items:
            address = by_type.get(item.address_type.value)
            if address is None:
                address = CustomerAddress(address_type=item.address_type.value, created_by=user_id)
                customer.addresses.append(address)
            self._set(address, {**item.model_dump(exclude={"address_type", "contact"}), "is_primary": address.address_type == primary}, user_id)
            if item.contact is None:
                address.contact = None
            else:
                if address.contact is None:
                    address.contact = CustomerContactPerson(created_by=user_id)
                self._set(address.contact, item.contact.model_dump(), user_id)
        db.flush()

    @staticmethod
    def _set(row, values: dict, user_id: int) -> None:
        for field, value in values.items():
            if getattr(row, field) != value:
                setattr(row, field, value)
                row.updated_by = user_id

    @staticmethod
    def _tab_names(missing: List[str]) -> str:
        return f"{' and '.join(missing)} tab{'s' if len(missing) > 1 else ''}"

    def _check_status_rules(self, before: Customer, merged: dict, submitted: dict) -> None:
        """A draft becomes active only by approval. Once submitted, a customer must stay complete; ones saved
        before drafts existed may still miss a tab, but cannot lose another."""
        missing = missing_tabs(merged.get)
        if before.pending_approval:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Customer '{before.customer_name}' is waiting for approval. It cannot be changed until it is approved or rejected.",
            )
        if before.is_draft:
            if submitted.get("active"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Customer '{before.customer_name}' is still a draft. "
                           + (f"Complete the {self._tab_names(missing)}, then submit it for approval." if missing else "Submit it for approval to activate it."),
                )
            if not before.submitted_at:
                return
        if merged["active"] and not before.active and missing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Complete the {self._tab_names(missing)} before activating customer '{before.customer_name}'.",
            )
        if set(missing) - set(before.missing_tabs):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"The required fields on the {self._tab_names(missing)} cannot be emptied.",
            )

    def _locked(self, db: Session, customer_id: int) -> Customer:
        customer = db.query(Customer).filter(Customer.id == customer_id).with_for_update().first()
        if not customer:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Customer with id {customer_id} not found")
        return customer

    def _request_approval(self, db: Session, customer: Customer, user_id: int) -> None:
        """Lock it until it is approved or rejected. It cannot be sold to meanwhile."""
        from app.modules.common.approval_service import ApprovalType, approval_service

        old = "Active" if customer.active else "Draft" if customer.is_draft and not customer.submitted_at else "Rejected" if customer.is_draft else "Inactive"
        if not customer.is_draft:
            customer.active_when_approved = customer.active
        customer.is_draft, customer.active = True, False
        customer.approval_id = approval_service.create_approval_request(
            db, ApprovalType.CUSTOMER, customer.id, customer.customer_no, branch_code="", requested_by=user_id,
            remarks=f"Pending approval for customer {customer.customer_name}",
        ).id
        customer.submitted_by = customer.updated_by = user_id
        customer.submitted_at = tz.now()
        customer.rejection_reason = None
        self._log_status(db, user_id, customer.id, "submit", old, "Pending Approval")

    def submit_for_approval(self, db: Session, customer_id: int, user_id: int, expected_version: Optional[str] = None) -> Customer:
        customer = self._locked(db, customer_id)
        if customer.pending_approval:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Customer '{customer.customer_name}' is already waiting for approval.")
        if not customer.is_draft:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Customer '{customer.customer_name}' is already approved.")
        ensure_not_stale(customer.updated_at, None, f"Customer '{customer.customer_name}'", expected_version)
        if customer.missing_tabs:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Complete the {self._tab_names(customer.missing_tabs)} before submitting customer '{customer.customer_name}'.",
            )
        self._request_approval(db, customer, user_id)
        db.commit()
        self._attach_user_names(db, [customer])
        return customer

    def resolve_approval(self, db: Session, customer_id: int, approval_id: int, approve: bool, remarks: Optional[str], user_id: int) -> None:
        """Approve -> active (inactive when it was before the edit); reject -> it stays blocked, with the reason, until corrected. Called only by the central approval
        service, which has checked the permission and the maker-checker rule."""
        from app.modules.common.approval_service import approval_service

        customer = self._locked(db, customer_id)
        if customer.approval_id != approval_id:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This customer is not waiting for this approval.")
        customer.approval_id = None
        customer.updated_by = user_id
        if approve:
            customer.is_draft, customer.active = False, customer.active_when_approved
            approval_service.approve(db, approval_id, user_id, remarks)
        else:
            customer.rejection_reason = remarks
            approval_service.reject(db, approval_id, user_id, remarks)
        self._log_status(db, user_id, customer_id, "approve" if approve else "reject", "Pending Approval",
                         "Rejected" if not approve else "Active" if customer.active else "Inactive",
                         None if approve else remarks)
        db.commit()

    @staticmethod
    def _log_status(db: Session, user_id: int, customer_id: int, action: str, old: str, new: str, reason: Optional[str] = None) -> None:
        values = {"status": {"old": old, "new": new}}
        if reason:
            values["reason"] = {"old": None, "new": reason}
        log_audit(db, user_id=user_id or 0, action=action, entity_type="customer", entity_id=customer_id,
                  changes={"fields": list(values), "values": values})

    def update_customer(self, db: Session, customer_id: int, customer: schemas.CustomerUpdate, user_id: int) -> Customer:
        submitted_fields = customer.model_dump(exclude_unset=True, exclude={"expected_version"})

        # Row lock first: the stale check, the rules and the write must not interleave with another save.
        before = self._locked(db, customer_id)
        ensure_not_stale(before.updated_at, None, f"Customer '{before.customer_name}'", customer.expected_version)

        merged = {c.name: getattr(before, c.name) for c in Customer.__table__.columns}
        merged["addresses"] = before.addresses
        merged.update(submitted_fields)
        to_check = dict(submitted_fields)
        if to_check.get("agent_user_id") == before.agent_user_id:
            to_check.pop("agent_user_id", None)  # an agent who left the sales department stays until changed
        self._check_references(db, to_check)
        if {"mobile_contact_number", "extra_contact_numbers", *schemas.CONTACT_PERSON_FIELDS} & set(submitted_fields):
            self._check_contact_details(merged)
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
        self._check_status_rules(before, merged, submitted_fields)
        # A new draft waits for Submit; after that every edit goes for approval by itself. The Active switch does not.
        only_status = set(submitted_fields) <= {"active"}
        reapprove = not only_status and (not before.is_draft or before.submitted_at is not None)
        was_rejected = before.is_draft
        submitted_fields.pop("addresses", None)
        agent_sent = submitted_fields.pop("shipping_agent", None) is not None
        agent_sent = "shipping_agent_id" in submitted_fields or agent_sent
        submitted_fields.pop("shipping_agent_id", None)
        before_values = {field: getattr(before, field) for field in submitted_fields}
        before_addresses = self._address_log(before)
        before_agent = self._shipping_agent_log(before)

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
            if customer.addresses is not None:
                self._save_addresses(db, updated_customer, customer.addresses, user_id)
                db.refresh(updated_customer)
                updated_customer.updated_at = tz.now()  # an address is part of the customer: other open copies are now stale
                after = self._address_log(updated_customer)
                before_values.update(before_addresses)
                submitted_fields.update({k: after.get(k) for k in {**before_addresses, **after}})
            if agent_sent:
                if customer.shipping_agent:
                    self._save_shipping_agent(db, updated_customer, customer.shipping_agent, user_id)
                db.refresh(updated_customer)
                before_values["shipping_agent"], submitted_fields["shipping_agent"] = before_agent, self._shipping_agent_log(updated_customer)
                if before_agent != submitted_fields["shipping_agent"]:
                    updated_customer.updated_at = tz.now()
            for values in (before_values, submitted_fields):
                if "extra_contact_numbers" in values:
                    values["extra_contact_numbers"] = ", ".join(values["extra_contact_numbers"]) or None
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
            if reapprove and (changes or was_rejected):
                self._request_approval(db, updated_customer, user_id)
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

