import json
from typing import Any
from uuid import uuid4

from sqlalchemy.orm import Session

from core.actions.base import ActionContext, ActionResult
from core.actions.executions import ActionExecutionService
from core.actions.registry import ActionHandlerRegistry
from core.agents.action import ActionAgent
from core.agents.events import ReportEvent
from core.approvals.service import ApprovalNotAuthorized, ApprovalService
from db.models import MonitorSite, User
from mcp.tools import handler_to_tool


class MCPAccessDenied(Exception):
    """Raised when an MCP caller cannot access the requested monitor or action."""


class MCPServer:
    def __init__(self, registry: ActionHandlerRegistry, db: Session, actor: User):
        self.registry = registry
        self.db = db
        self.actor = actor
        self.action_agent = ActionAgent(registry, db=db)

    def list_tools(self) -> list[dict[str, Any]]:
        tools = []
        for handler_name in self.registry.list():
            handler = self.registry.get(handler_name)
            if handler:
                tools.append(handler_to_tool(handler))
        return tools

    def call_tool(self, name: str, arguments: dict, site_id: int) -> dict[str, Any]:
        site = (
            self.db.query(MonitorSite)
            .filter(
                MonitorSite.id == site_id,
                MonitorSite.user_id == self.actor.id,
            )
            .first()
        )
        if not site:
            raise MCPAccessDenied()

        handler = self.registry.get(name)
        if not handler:
            raise ValueError(f"Handler not found: {name}")
        enabled_actions = site.actions_enabled
        if not isinstance(enabled_actions, list) or name not in enabled_actions:
            raise MCPAccessDenied()

        payload = arguments.get("payload", {}) if isinstance(arguments, dict) else {}
        if not isinstance(payload, dict):
            payload = {}

        report = ReportEvent(
            run_id=f"mcp-{uuid4().hex}",
            site_id=site_id,
            title=self._report_text(payload, ("subject", "title"), f"MCP Tool Call: {name}"),
            summary=self._report_text(
                payload,
                ("body", "message", "summary", "content"),
                f"Manual tool invocation via MCP: {name}",
            ),
        )
        context = ActionContext(site=site, report=report)
        proposals = [proposal for proposal in handler.propose(context) if proposal.type == name]
        if not proposals:
            return self._result(
                ActionResult(
                    success=False,
                    type=name,
                    message="Action is not configured for this monitor",
                )
            )

        proposal = proposals[0]
        if self.action_agent._requires_approval(site, proposal):
            try:
                approval = ApprovalService(self.db, registry=self.registry).create_pending(
                    actor=self.actor,
                    site=site,
                    run_id=report.run_id,
                    proposal=proposal,
                )
            except ApprovalNotAuthorized:
                raise MCPAccessDenied() from None
            return self._result(
                ActionResult(
                    success=False,
                    type=name,
                    message="Action queued for approval",
                    output={
                        "approval_required": True,
                        "approval_id": approval.id,
                        "status": approval.status,
                    },
                )
            )

        return self._result(
            ActionExecutionService.execute(
                self.db,
                handler,
                proposal,
                run_id=report.run_id,
                site_id=site.id,
                retry_source="mcp",
                authorized_user_id=self.actor.id,
            )
        )

    @staticmethod
    def _report_text(payload: dict, fields: tuple[str, ...], default: str) -> str:
        for field in fields:
            value = payload.get(field)
            if isinstance(value, str):
                return value
        return default

    @staticmethod
    def _result(result: ActionResult) -> dict[str, Any]:
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps({
                        "success": result.success,
                        "type": result.type,
                        "message": result.message,
                        "output": result.output,
                    })
                }
            ]
        }
