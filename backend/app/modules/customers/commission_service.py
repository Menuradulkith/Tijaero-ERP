"""
Customer Agent Commission Service
Business logic for commission management
"""

from typing import List, Optional
from datetime import datetime, date
from decimal import Decimal
from app.core import timezone as tz
from sqlalchemy.orm import Session
from fastapi import HTTPException, status

from app.common.audit import log_audit
from app.auth.dependencies import validate_branch_access
from app.modules.customers.commission_repository import commission_repository
from app.modules.finance.guards import refuse_maker, serialize
from app.modules.customers.commission_schemas import (
    CustomerAgentCommissionCreate,
    CustomerAgentCommissionUpdate,
    CustomerAgentCommissionWithDetails,
    CustomerAgentCommissionPaymentCreate,
    CustomerAgentCommissionPaymentUpdate,
    CustomerAgentCommissionPaymentWithItems,
    CommissionPaymentItemWithDetails,
    AgentCommissionSummary,
    CommissionListResponse,
)
from app.modules.customers.commission_models import (
    CustomerAgentCommission,
    CustomerAgentCommissionPayment,
    CustomerAgentCommissionPaymentItem,
)
from app.modules.customers.models import Customer
from app.modules.sales.models import Invoice


class CommissionService:
    """Service for managing customer agent commissions"""

    # =========================================================================
    # Commissions
    # =========================================================================

    @staticmethod
    def check_scope(db: Session, user, commission_id: Optional[int] = None, payment_id: Optional[int] = None) -> None:
        """404 for a commission (its invoice's branch) or commission payment of a branch the user is not in."""
        if commission_id is not None:
            branch = db.query(Invoice.branch_code).join(CustomerAgentCommission, CustomerAgentCommission.invoice_id == Invoice.id).filter(
                CustomerAgentCommission.id == commission_id).scalar()
        else:
            branch = db.query(CustomerAgentCommissionPayment.branch_code).filter(CustomerAgentCommissionPayment.id == payment_id).scalar()
        if branch and not validate_branch_access(user, branch):
            what = f"Commission with id {commission_id}" if commission_id is not None else f"Commission payment with id {payment_id}"
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{what} not found")

    def get_commission(self, db: Session, commission_id: int) -> CustomerAgentCommission:
        commission = commission_repository.get_commission_by_id(db, commission_id)
        if not commission:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Commission with id {commission_id} not found"
            )
        return commission

    def get_commissions(
        self,
        db: Session,
        skip: int = 0,
        limit: int = 100,
        agent_id: Optional[int] = None,
        commission_status: Optional[str] = None,
        search: Optional[str] = None,
        date_from: Optional[date] = None,
        date_to: Optional[date] = None,
        branch_codes: Optional[List[str]] = None,
    ) -> CommissionListResponse:
        """Get paginated commissions with details"""
        enriched, total = commission_repository.get_commissions(
            db, skip, limit, agent_id, commission_status, search, date_from, date_to, branch_codes
        )

        items = []
        for entry in enriched:
            commission = entry["commission"]
            item = CustomerAgentCommissionWithDetails(
                id=commission.id,
                invoice_id=commission.invoice_id,
                customer_agent_id=commission.customer_agent_id,
                represented_customer_id=commission.represented_customer_id,
                invoice_amount=commission.invoice_amount,
                commission_type=commission.commission_type,
                commission_rate=commission.commission_rate,
                commission_amount=commission.commission_amount,
                status=commission.status,
                approved_by=commission.approved_by,
                approved_date=commission.approved_date,
                remarks=commission.remarks,
                created_at=commission.created_at,
                updated_at=commission.updated_at,
                agent_name=entry["agent_name"],
                customer_name=entry["customer_name"],
                invoice_no=entry["invoice_no"],
                total_paid=entry["total_paid"],
            )
            items.append(item)

        return CommissionListResponse(items=items, total=total)

    def create_commission(
        self,
        db: Session,
        data: CustomerAgentCommissionCreate,
        user=None,
    ) -> CustomerAgentCommission:
        """Create a new commission record"""
        # Validate agent exists and is_customer_agent
        agent = db.query(Customer).filter(Customer.id == data.customer_agent_id).first()
        if not agent:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Customer Agent with id {data.customer_agent_id} not found"
            )
        if not agent.is_customer_agent:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Customer '{agent.customer_name}' is not registered as a customer agent"
            )

        # Validate represented customer exists
        customer = db.query(Customer).filter(Customer.id == data.represented_customer_id).first()
        if not customer:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Represented customer with id {data.represented_customer_id} not found"
            )

        # Validate invoice exists
        invoice = db.query(Invoice).filter(Invoice.id == data.invoice_id).first()
        if not invoice:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Invoice with id {data.invoice_id} not found"
            )
        # SAL-20: an invoice of a branch the caller cannot see does not exist for them
        if user is not None and not validate_branch_access(user, invoice.branch_code):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Invoice with id {data.invoice_id} not found"
            )
        # SAL-19: the represented customer is the invoice's customer
        if data.represented_customer_id != invoice.customer_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invoice {invoice.invoice_no} belongs to customer {invoice.customer_id}, not {data.represented_customer_id}.",
            )

        # Validate commission type
        if data.commission_type not in ["PERCENT", "AMOUNT"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="commission_type must be 'PERCENT' or 'AMOUNT'"
            )

        if data.commission_type == "PERCENT" and (data.commission_rate is None or data.commission_rate <= 0):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="commission_rate is required and must be > 0 for PERCENT type"
            )

        # One live commission per invoice and agent - a second one would pay
        # the agent twice for the same sale.
        serialize(db, "agent-commission", data.invoice_id, data.customer_agent_id)
        existing = db.query(CustomerAgentCommission).filter(
            CustomerAgentCommission.invoice_id == data.invoice_id,
            CustomerAgentCommission.customer_agent_id == data.customer_agent_id,
            CustomerAgentCommission.status != "cancelled",
        ).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"This agent already has a commission for invoice {invoice.invoice_no} "
                    f"(status '{existing.status}'). Edit that one instead of adding another."
                )
            )

        commission_data = data.model_dump()
        # The invoice amount always comes from the real invoice, never the request.
        commission_data["invoice_amount"] = Decimal(str(invoice.grand_total or 0))
        self._check_commission_amount(
            commission_data["invoice_amount"], data.commission_type,
            data.commission_rate, data.commission_amount,
        )
        return commission_repository.create_commission(db, commission_data)

    @staticmethod
    def _check_commission_amount(invoice_amount, commission_type, commission_rate, commission_amount) -> None:
        """Commission must fit inside the invoice, and a PERCENT commission must
        equal rate x invoice amount (to the cent)."""
        invoice_amount = Decimal(str(invoice_amount or 0))
        amount = Decimal(str(commission_amount or 0))
        if amount > invoice_amount:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Commission amount ({amount}) cannot be more than the invoice amount "
                    f"({invoice_amount})."
                )
            )
        if commission_type == "PERCENT" and commission_rate is not None:
            expected = (invoice_amount * Decimal(str(commission_rate)) / Decimal("100")).quantize(Decimal("0.01"))
            if abs(amount - expected) > Decimal("0.01"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Commission amount ({amount}) does not match {commission_rate}% of the "
                        f"invoice amount ({invoice_amount}). It should be {expected}."
                    )
                )

    def update_commission(
        self,
        db: Session,
        commission_id: int,
        data: CustomerAgentCommissionUpdate,
    ) -> CustomerAgentCommission:
        """Update a commission record"""
        # Lock the commission row to prevent concurrent update/delete race
        commission = db.query(CustomerAgentCommission).filter(
            CustomerAgentCommission.id == commission_id
        ).with_for_update().first()
        if not commission:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Commission with id {commission_id} not found"
            )

        if commission.status == "paid":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot update a paid commission"
            )

        update_data = data.model_dump(exclude_unset=True)
        # SAL-08: the status only moves through approve / decline / payment verification
        if "status" in update_data:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The commission status cannot be edited; use approve, decline or a commission payment.",
            )
        if commission.status != "pending":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Only a pending commission can be edited (current status: {commission.status}).",
            )
        if {"commission_type", "commission_rate", "commission_amount"} & update_data.keys():
            new_type = update_data.get("commission_type", commission.commission_type)
            if new_type not in ("PERCENT", "AMOUNT"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="commission_type must be 'PERCENT' or 'AMOUNT'"
                )
            self._check_commission_amount(
                commission.invoice_amount,
                new_type,
                update_data.get("commission_rate", commission.commission_rate),
                update_data.get("commission_amount", commission.commission_amount),
            )
        updated = commission_repository.update_commission(db, commission_id, update_data)
        if not updated:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Commission with id {commission_id} not found"
            )
        return updated

    def approve_commission(
        self,
        db: Session,
        commission_id: int,
        approved_by: int,
        user=None,
    ) -> CustomerAgentCommission:
        """Approve a pending commission (not one you entered yourself)"""
        # Lock the commission row to prevent concurrent approval
        commission = db.query(CustomerAgentCommission).filter(
            CustomerAgentCommission.id == commission_id
        ).with_for_update().first()
        
        if not commission:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Commission with id {commission_id} not found"
            )

        if commission.status != "pending":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Commission is '{commission.status}', only 'pending' commissions can be approved"
            )
        refuse_maker(user, commission.created_by, detail="You cannot approve a commission you entered")

        update_data = {
            "status": "approved",
            "approved_by": approved_by,
            "approved_date": tz.now(),
        }
        return commission_repository.update_commission(db, commission_id, update_data)

    def decline_commission(
        self,
        db: Session,
        commission_id: int,
        declined_by: int,
    ) -> CustomerAgentCommission:
        """Decline/Cancel a pending or approved commission"""
        commission = db.query(CustomerAgentCommission).filter(
            CustomerAgentCommission.id == commission_id
        ).with_for_update().first()
        
        if not commission:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Commission with id {commission_id} not found"
            )

        if commission.status not in ("pending", "approved"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Commission is '{commission.status}', only pending or approved commissions can be declined"
            )

        # Money already set aside for this commission (a pending or verified
        # payment) - cancel that payment first, or the agent is paid for a
        # commission that no longer exists.
        live_payment = db.query(CustomerAgentCommissionPayment.payment_no).join(
            CustomerAgentCommissionPaymentItem,
            CustomerAgentCommissionPaymentItem.payment_id == CustomerAgentCommissionPayment.id,
        ).filter(
            CustomerAgentCommissionPaymentItem.commission_id == commission.id,
            CustomerAgentCommissionPayment.status != "cancelled",
        ).first()
        if live_payment:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"This commission already has payment {live_payment[0]}. "
                    f"Cancel that payment before declining the commission."
                )
            )

        update_data = {
            "status": "cancelled",
        }
        return commission_repository.update_commission(db, commission_id, update_data)

    def delete_commission(self, db: Session, commission_id: int) -> dict:
        """Delete a pending commission"""
        # Lock the commission row to prevent concurrent delete/approve race
        commission = db.query(CustomerAgentCommission).filter(
            CustomerAgentCommission.id == commission_id
        ).with_for_update().first()
        if not commission:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Commission with id {commission_id} not found"
            )

        if commission.status != "pending":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot delete commission with status '{commission.status}'. Only pending commissions can be deleted."
            )

        success = commission_repository.delete_commission(db, commission_id)
        if not success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Failed to delete commission"
            )
        return {"message": "Commission deleted successfully"}

    # =========================================================================
    # Commission Payments
    # =========================================================================

    def get_payment(self, db: Session, payment_id: int) -> CustomerAgentCommissionPayment:
        payment = commission_repository.get_payment_by_id(db, payment_id)
        if not payment:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Commission payment with id {payment_id} not found"
            )
        return payment

    def get_payments(
        self,
        db: Session,
        skip: int = 0,
        limit: int = 100,
        agent_id: Optional[int] = None,
        payment_status: Optional[str] = None,
        search: Optional[str] = None,
        branch_codes: Optional[List[str]] = None,
    ) -> dict:
        """Get paginated payments with details"""
        enriched, total = commission_repository.get_payments(
            db, skip, limit, agent_id, payment_status, search, branch_codes
        )

        items = []
        for entry in enriched:
            payment = entry["payment"]
            item = {
                **payment.__dict__,
                "agent_name": entry["agent_name"],
            }
            # Remove SQLAlchemy internal state
            item.pop("_sa_instance_state", None)
            items.append(item)

        return {"items": items, "total": total}

    def get_payment_with_items(self, db: Session, payment_id: int) -> dict:
        """Get payment with items and details"""
        result = commission_repository.get_payment_with_items(db, payment_id)
        if not result:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Commission payment with id {payment_id} not found"
            )
        return result

    def create_payment(
        self,
        db: Session,
        data: CustomerAgentCommissionPaymentCreate,
        created_by: int,
    ) -> CustomerAgentCommissionPayment:
        """Create a commission payment"""
        # Validate agent exists and is_customer_agent
        agent = db.query(Customer).filter(Customer.id == data.customer_agent_id).first()
        if not agent:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Customer Agent with id {data.customer_agent_id} not found"
            )
        if not agent.is_customer_agent:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Customer '{agent.customer_name}' is not registered as a customer agent"
            )

        # Validate all commission items.
        #
        # Standard maker-checker flow:
        #   1. Commission must be APPROVED before it can be paid (approval gate).
        #   2. The amount paid against a commission can never exceed its
        #      outstanding balance (no overpayment).
        #   3. The payment is created in 'pending' status. NO GL is posted and
        #      the commission is NOT marked 'paid' yet - that only happens when
        #      the payment is verified (see verify_payment). This guarantees an
        #      unverified or cancelled payment never touches the ledger.
        total_items_amount = Decimal("0")
        for item in data.items:
            # Lock the commission row to serialize concurrent payment creation
            commission = db.query(CustomerAgentCommission).filter(
                CustomerAgentCommission.id == item.commission_id
            ).with_for_update().first()
            if not commission:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Commission with id {item.commission_id} not found"
                )
            if commission.customer_agent_id != data.customer_agent_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Commission {item.commission_id} does not belong to agent {data.customer_agent_id}"
                )
            if commission.status != "approved":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Commission {item.commission_id} is '{commission.status}'. "
                        f"Only approved commissions can be paid - approve it first."
                    )
                )

            paid_amount = Decimal(str(item.paid_amount or 0))
            if paid_amount <= 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Paid amount for commission {item.commission_id} must be greater than zero"
                )

            # Cap at the remaining balance - count every active (non-cancelled)
            # payment item already recorded against this commission.
            already_committed = db.query(
                func.coalesce(func.sum(CustomerAgentCommissionPaymentItem.paid_amount), 0)
            ).join(
                CustomerAgentCommissionPayment,
                CustomerAgentCommissionPaymentItem.payment_id == CustomerAgentCommissionPayment.id
            ).filter(
                CustomerAgentCommissionPaymentItem.commission_id == commission.id,
                CustomerAgentCommissionPayment.status != "cancelled",
            ).scalar()
            remaining = Decimal(str(commission.commission_amount)) - Decimal(str(already_committed))
            if paid_amount - remaining > Decimal("0.01"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Paid amount ({paid_amount}) for commission {item.commission_id} "
                        f"exceeds the remaining balance ({remaining})."
                    )
                )
            total_items_amount += paid_amount

        # Validate total payment matches items (with tolerance for floating point)
        if abs(total_items_amount - Decimal(str(data.payment_amount))) > Decimal("0.01"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Payment amount ({data.payment_amount}) does not match sum of items ({total_items_amount})"
            )

        payment_data = data.model_dump(exclude={"items"})
        payment_data["created_by"] = created_by
        items_data = [item.model_dump() for item in data.items]

        # Create the payment in 'pending' status. No ledger impact until verified.
        payment = commission_repository.create_payment(db, payment_data, items_data)
        log_audit(
            db, user_id=created_by or 0, action="create",
            entity_type="commission_payment", entity_id=payment.id,
            changes={"payment_no": payment.payment_no, "payment_amount": str(payment.payment_amount)},
        )
        db.commit()
        return payment

    def verify_payment(
        self,
        db: Session,
        payment_id: int,
        verified_by: int,
        user=None,
    ) -> CustomerAgentCommissionPayment:
        """Verify a payment.

        This is the checker step of the maker-checker flow. Verifying a payment
        is the only place that (a) posts the commission expense to the GL and
        (b) marks fully-covered commissions as 'paid'.
        """
        refuse_maker(user, db.query(CustomerAgentCommissionPayment.created_by).filter(
            CustomerAgentCommissionPayment.id == payment_id).scalar(), detail="You cannot verify a commission payment you entered")
        payment = commission_repository.verify_payment(db, payment_id, verified_by)
        if not payment:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Payment not found or is not in 'pending' status"
            )

        # Mark commissions as 'paid' once their verified coverage reaches the
        # full commission amount. Only verified payments count toward 'paid'.
        for item in payment.items:
            commission = db.query(CustomerAgentCommission).filter(
                CustomerAgentCommission.id == item.commission_id
            ).with_for_update().first()
            if commission and commission.status == "approved":
                total_verified = db.query(
                    func.coalesce(func.sum(CustomerAgentCommissionPaymentItem.paid_amount), 0)
                ).join(
                    CustomerAgentCommissionPayment,
                    CustomerAgentCommissionPaymentItem.payment_id == CustomerAgentCommissionPayment.id
                ).filter(
                    CustomerAgentCommissionPaymentItem.commission_id == commission.id,
                    CustomerAgentCommissionPayment.status == "verified",
                ).scalar()
                if Decimal(str(total_verified)) >= Decimal(str(commission.commission_amount)):
                    commission.status = "paid"
        log_audit(
            db, user_id=verified_by or 0, action="verify",
            entity_type="commission_payment", entity_id=payment.id,
            changes={"status": "verified"},
        )
        db.commit()

        # ── GL Auto-Posting: Commission Payment Verified ────────────────
        # Dr 5150 Commission Expense / Cr 1020 Bank (or 1010 Cash). Idempotent.
        try:
            from app.modules.finance.purchase_expense_payroll_gl import PurchaseExpensePayrollGL
            gl_service = PurchaseExpensePayrollGL(db)
            gl_service.post_commission_payment_to_gl(payment, user_id=verified_by)
            db.commit()
        except Exception as gl_err:
            import logging
            logging.getLogger(__name__).warning(f"GL posting for commission payment {payment.payment_no} failed (non-blocking): {gl_err}")
            db.rollback()
            from app.modules.finance.gl_posting_service import record_gl_commit_failure
            record_gl_commit_failure(
                db, reference_type="CommissionPayment", reference_id=payment.id, reference_no=payment.payment_no,
                transaction_type="Payment", branch_code=payment.branch_code, error=gl_err, user_id=verified_by,
                description=f"Commission payment GL commit failed ({payment.payment_no})",
            )
        # ────────────────────────────────────────────────────────────────

        return payment

    def cancel_payment(self, db: Session, payment_id: int, cancelled_by: Optional[int] = None) -> CustomerAgentCommissionPayment:
        """Cancel a pending payment.

        Only 'pending' payments can be cancelled, and pending payments never
        post to the GL nor mark commissions as 'paid', so there is no ledger
        entry to reverse here. We still re-evaluate the linked commissions
        defensively so any stale 'paid' status (e.g. legacy data) is corrected
        back to 'approved' when verified coverage no longer reaches the total.
        """
        payment = commission_repository.cancel_payment(db, payment_id)
        if not payment:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Payment not found or is not in 'pending' status"
            )

        for item in payment.items:
            commission = db.query(CustomerAgentCommission).filter(
                CustomerAgentCommission.id == item.commission_id
            ).with_for_update().first()
            if commission and commission.status == "paid":
                total_verified = db.query(
                    func.coalesce(func.sum(CustomerAgentCommissionPaymentItem.paid_amount), 0)
                ).join(
                    CustomerAgentCommissionPayment,
                    CustomerAgentCommissionPaymentItem.payment_id == CustomerAgentCommissionPayment.id
                ).filter(
                    CustomerAgentCommissionPaymentItem.commission_id == commission.id,
                    CustomerAgentCommissionPayment.status == "verified",
                ).scalar()
                if Decimal(str(total_verified)) < Decimal(str(commission.commission_amount)):
                    commission.status = "approved"
        log_audit(
            db, user_id=cancelled_by or 0, action="cancel",
            entity_type="commission_payment", entity_id=payment.id,
            changes={"status": "cancelled"},
        )
        db.commit()

        return payment

    # =========================================================================
    # Summaries
    # =========================================================================

    def get_agent_summary(self, db: Session, agent_id: int, branch_codes: Optional[List[str]] = None) -> AgentCommissionSummary:
        """Get commission summary for an agent"""
        summary_data = commission_repository.get_agent_commission_summary(db, agent_id, branch_codes)
        if not summary_data:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Agent with id {agent_id} not found"
            )
        return AgentCommissionSummary(**summary_data)

    def get_all_agents_summary(self, db: Session, branch_codes: Optional[List[str]] = None) -> List[AgentCommissionSummary]:
        """Get commission summaries for all agents"""
        summaries = commission_repository.get_all_agents_with_commissions(db, branch_codes)
        return [AgentCommissionSummary(**s) for s in summaries]

    def get_pending_commissions_for_agent(self, db: Session, agent_id: int, branch_codes: Optional[List[str]] = None) -> List[CustomerAgentCommission]:
        """Get pending/approved commissions for an agent (for payment creation)"""
        agent = db.query(Customer).filter(Customer.id == agent_id).first()
        if not agent:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Agent with id {agent_id} not found"
            )
        if not agent.is_customer_agent:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Customer '{agent.customer_name}' is not a customer agent"
            )
        return commission_repository.get_pending_commissions_by_agent(db, agent_id, branch_codes)

    # =========================================================================
    # Report Methods (Scenario 19)
    # =========================================================================

    def get_pending_commissions_report(
        self,
        db: Session,
        agent_id: Optional[int] = None,
        date_from: Optional[date] = None,
        date_to: Optional[date] = None,
        branch_codes: Optional[List[str]] = None,
    ) -> List[CustomerAgentCommissionWithDetails]:
        """Scenario 19.1: Pending commissions report"""
        enriched = commission_repository.get_pending_commissions_report(db, agent_id, date_from, date_to, branch_codes)
        items = []
        for entry in enriched:
            commission = entry["commission"]
            items.append(CustomerAgentCommissionWithDetails(
                id=commission.id,
                invoice_id=commission.invoice_id,
                customer_agent_id=commission.customer_agent_id,
                represented_customer_id=commission.represented_customer_id,
                invoice_amount=commission.invoice_amount,
                commission_type=commission.commission_type,
                commission_rate=commission.commission_rate,
                commission_amount=commission.commission_amount,
                status=commission.status,
                approved_by=commission.approved_by,
                approved_date=commission.approved_date,
                remarks=commission.remarks,
                created_at=commission.created_at,
                updated_at=commission.updated_at,
                agent_name=entry["agent_name"],
                customer_name=entry["customer_name"],
                invoice_no=entry["invoice_no"],
                total_paid=entry["total_paid"],
            ))
        return items

    def get_agent_summary_report(
        self,
        db: Session,
        agent_id: Optional[int] = None,
        date_from: Optional[date] = None,
        date_to: Optional[date] = None,
        branch_codes: Optional[List[str]] = None,
    ) -> List[AgentCommissionSummary]:
        """Scenario 19.2: Agent commission summary report"""
        summaries = commission_repository.get_agent_summary_with_date_range(
            db, agent_id, date_from, date_to, branch_codes
        )
        return [AgentCommissionSummary(**s) for s in summaries]

    def get_payment_history_report(
        self,
        db: Session,
        agent_id: Optional[int] = None,
        date_from: Optional[date] = None,
        date_to: Optional[date] = None,
        skip: int = 0,
        limit: int = 100,
        branch_codes: Optional[List[str]] = None,
    ) -> dict:
        """Scenario 19.3: Payment history report"""
        enriched, total = commission_repository.get_payment_history(
            db, agent_id, date_from, date_to, skip, limit, branch_codes
        )
        items = []
        for entry in enriched:
            payment = entry["payment"]
            item = {
                **payment.__dict__,
                "agent_name": entry["agent_name"],
                "items": entry["items"],
            }
            item.pop("_sa_instance_state", None)
            items.append(item)
        return {"items": items, "total": total}


# Import func for payment creation
from sqlalchemy import func

commission_service = CommissionService()
