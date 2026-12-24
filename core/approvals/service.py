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
from db.models import (
    ApprovalRequest,
    MonitorSite,
    User,
    WorkflowDefinition,
    WorkflowNodeRun,
    WorkflowRun,
    WorkflowRunStatus,
)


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
        expired_ids = [req.id for req in stale]
        for req in stale:
            req.status = "expired"
            req.resolved_at = datetime.utcnow()
        if stale:
            self.db.commit()
            from core.workflow.runner import resume_workflow_from_approval

            for req_id in expired_ids:
                resume_workflow_from_approval(
                    self.db, req_id, registry=self.registry
                )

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

    def _parent_workflow_eligibility_error(self, req: ApprovalRequest) -> Optional[str]:
        """Return a conflict reason if a workflow-linked approval is no longer eligible."""
        node_run = (
            self.db.query(WorkflowNodeRun)
            .filter(WorkflowNodeRun.approval_request_id == req.id)
            .first()
        )
        wf_run: Optional[WorkflowRun] = None
        if node_run is not None:
            wf_run = (
                self.db.query(WorkflowRun)
                .filter(WorkflowRun.id == node_run.workflow_run_id)
                .first()
            )
            if wf_run is None:
                return "parent workflow run not found"
        elif isinstance(req.run_id, str) and req.run_id.startswith("wfr-"):
            wf_run_id = req.run_id.rsplit(":", 1)[0] if ":" in req.run_id else req.run_id
            wf_run = (
                self.db.query(WorkflowRun)
                .filter(WorkflowRun.run_id == wf_run_id)
                .first()
            )
            if wf_run is None:
                return "parent workflow run not found"
        else:
            return None

        if wf_run.status != WorkflowRunStatus.WAITING.value:
            return f"parent workflow run is {wf_run.status}"

        wf_def = (
            self.db.query(WorkflowDefinition)
            .filter(WorkflowDefinition.id == wf_run.workflow_id)
            .first()
        )
        if wf_def is None or not wf_def.enabled:
            return "workflow definition is disabled"
        return None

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
        conflict_reason = self._parent_workflow_eligibility_error(req)
        if conflict_reason is not None:
            raise ApprovalConflict(conflict_reason)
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

        # Re-check parent workflow state after acquiring the atomic claim to close
        # any race with concurrent run cancellation or workflow disablement.
        self.db.expire_all()
        post_claim_conflict = self._parent_workflow_eligibility_error(req)
        if post_claim_conflict is not None:
            reloaded = (
                self.db.query(ApprovalRequest)
                .filter(ApprovalRequest.id == req.id)
                .first()
            )
            if reloaded is not None and reloaded.status == "resolving":
                if "disabled" in post_claim_conflict:
                    reloaded.status = "pending"
                else:
                    reloaded.status = "cancelled"
                    reloaded.resolved_at = datetime.utcnow()
                    reloaded.error_message = post_claim_conflict
                self.db.commit()
            raise ApprovalConflict(post_claim_conflict)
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
        if req.status == "approved":
            from core.workflow.runner import resume_workflow_from_approval

            resume_workflow_from_approval(self.db, req.id, registry=self.registry)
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
        from core.workflow.runner import resume_workflow_from_approval

        resume_workflow_from_approval(self.db, req.id, registry=self.registry)
