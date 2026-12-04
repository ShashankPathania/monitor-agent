"""
Human-in-the-loop approval workflow: list, approve (execute), reject, lazy-expire.
"""

from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from core.actions.base import ProposedAction, ActionResult
from core.actions.executions import ActionExecutionService
from core.actions.registry import ActionHandlerRegistry, build_default_registry
from core.approvals.proposal_snapshot import (
    ProposalSnapshotError,
    attach_proposal_snapshot,
    load_approved_proposal,
)
from config.settings import APPROVAL_TTL_HOURS
from db.models import ApprovalRequest, User, MonitorSite


class ApprovalConflict(Exception):
    pass


class ApprovalNotAuthorized(Exception):
    pass


class ApprovalService:
    def __init__(self, db: Session, registry: Optional[ActionHandlerRegistry] = None):
        self.db = db
        self.registry = registry or build_default_registry()

    def create_pending(
        self,
        actor: User,
        site: MonitorSite,
        run_id: str,
        proposal: ProposedAction,
        *,
        change_id: Optional[int] = None,
    ) -> ApprovalRequest:
        enabled_actions = site.actions_enabled
        if (
            site.user_id != actor.id
            or not isinstance(enabled_actions, list)
            or proposal.type not in enabled_actions
        ):
            raise ApprovalNotAuthorized()
        handler = self.registry.get(proposal.type)
        if handler is None:
            raise ProposalSnapshotError("Approval proposal is invalid or outdated")
        request = ApprovalRequest(
            run_id=run_id,
            site_id=site.id,
            change_id=change_id,
            action_type=proposal.type,
            risk_score=proposal.risk_score,
            payload={},
            status="pending",
            user_id=site.user_id,
        )
        self.db.add(request)
        try:
            attach_proposal_snapshot(self.db, request, proposal, handler)
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        self.db.refresh(request)
        return request

    def _expire_stale(self) -> None:
        cutoff = datetime.utcnow() - timedelta(hours=APPROVAL_TTL_HOURS)
        stale = (
            self.db.query(ApprovalRequest)
            .filter(ApprovalRequest.status.in_(["pending", "resolving"]))
            .filter(ApprovalRequest.created_at < cutoff)
            .all()
        )
        for req in stale:
            req.status = "expired"
            req.resolved_at = datetime.utcnow()
        if stale:
            self.db.commit()

    def _claim(self, request_id: int) -> bool:
        claimed = (
            self.db.query(ApprovalRequest)
            .filter(ApprovalRequest.id == request_id)
            .filter(ApprovalRequest.status == "pending")
            .update({ApprovalRequest.status: "resolving"}, synchronize_session=False)
        )
        return claimed == 1

    def list(self, actor: User, status: Optional[str] = None):
        self._expire_stale()
        query = self.db.query(ApprovalRequest)
        if actor.role != "admin":
            site_ids = [
                s.id for s in self.db.query(MonitorSite.id).filter(MonitorSite.user_id == actor.id).all()
            ]
            query = query.filter(ApprovalRequest.site_id.in_(site_ids))
        if status:
            query = query.filter(ApprovalRequest.status == status)
        return query.order_by(ApprovalRequest.created_at.desc()).all()

    def _ensure_can_act(self, req: ApprovalRequest, actor: User) -> Optional[MonitorSite]:
        site = self.db.query(MonitorSite).filter(MonitorSite.id == req.site_id).first()
        if site is None:
            if req.site_id is None and actor.role == "admin":
                return None
            raise ApprovalNotAuthorized()
        if actor.role != "admin" and site.user_id != actor.id:
            raise ApprovalNotAuthorized()
        return site

    def approve(self, req: ApprovalRequest, actor: User) -> ActionResult:
        self._expire_stale()
        site = self._ensure_can_act(req, actor)
        if (
            site is not None
            and (
                not isinstance(site.actions_enabled, list)
                or req.action_type not in site.actions_enabled
            )
        ):
            raise ApprovalNotAuthorized()
        if req.status != "pending":
            raise ApprovalConflict("request already resolved or expired")
        handler = self.registry.get(req.action_type)
        if handler is None:
            return self._fail_invalid_snapshot(req, actor)
        try:
            proposed = load_approved_proposal(req, handler)
        except ProposalSnapshotError:
            return self._fail_invalid_snapshot(req, actor)

        if not self._claim(req.id):
            raise ApprovalConflict("request already resolved or expired")
        self.db.commit()
        try:
            result = ActionExecutionService.execute(
                self.db,
                handler,
                proposed,
                run_id=req.run_id,
                site_id=req.site_id,
                change_id=req.change_id,
                approval_request_id=req.id,
            )
        except Exception:
            self.db.rollback()
            req.status = "failed"
            req.resolved_at = datetime.utcnow()
            req.resolved_by = actor.id
            req.error_message = "Action outcome unknown; manual review is required."
            self.db.commit()
            raise
        if result.retry_scheduled:
            req.status = "resolving"
            req.error_message = "Action delivery retry is scheduled."
        else:
            req.status = "approved" if result.success else "failed"
            req.resolved_at = datetime.utcnow()
            req.resolved_by = actor.id
        if result.success:
            req.output = result.output
        elif not result.retry_scheduled:
            req.error_message = result.message
        self.db.commit()
        return result

    def _fail_invalid_snapshot(
        self, req: ApprovalRequest, actor: User
    ) -> ActionResult:
        req.status = "failed"
        req.resolved_at = datetime.utcnow()
        req.resolved_by = actor.id
        req.error_message = (
            "The approved proposal is invalid or outdated; a new approval is required."
        )
        self.db.commit()
        return ActionResult(
            success=False,
            type=req.action_type,
            message=req.error_message,
        )

    def reject(self, req: ApprovalRequest, actor: User) -> None:
        self._expire_stale()
        self._ensure_can_act(req, actor)
        if not self._claim(req.id):
            raise ApprovalConflict("request already resolved or expired")
        req.status = "rejected"
        req.resolved_at = datetime.utcnow()
        req.resolved_by = actor.id
        self.db.commit()
