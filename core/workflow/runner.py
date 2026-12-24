"""Durable, checkpointed WorkflowRunner for condition, transform, and action nodes."""

from collections import defaultdict
from datetime import datetime, timedelta
import json
import logging
import re
import threading
from typing import Any, Optional

from sqlalchemy import update
from sqlalchemy.orm import Session

from core.actions.base import ProposedAction
from core.actions.executions import ActionExecutionService
from core.actions.registry import ActionHandlerRegistry, build_default_registry
from core.approvals.service import ApprovalService
from core.llm.config import TaskProfile
from core.llm.router import LLMError, LLMRouter
from core.platform_settings import is_global_automation_paused
from core.workflow.ai_schemas import ValidationError, validate_ai_output
from core.workflow.expressions import evaluate_expression
from core.workflow.schema import (
    AIOperationNode,
    ActionNode,
    ApprovalNode,
    ConditionNode,
    TransformNode,
    WaitNode,
    WorkflowDefinition,
    WorkflowNode,
)
from core.workflow.validator import validate_workflow
from db.base import SessionLocal
from db.models import (
    ActionExecution,
    ApprovalRequest,
    MonitorSite,
    User,
    WorkflowDefinition as WorkflowDefinitionModel,
    WorkflowNodeRun,
    WorkflowNodeRunStatus,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowVersion,
)

logger = logging.getLogger(__name__)

_TEMPLATE_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-~+/]+=*", re.IGNORECASE)
_QUERY_SECRET_RE = re.compile(
    r"([?&](?:token|api_key|apikey|secret|password|sig|signature|key)=)[^&\s]+",
    re.IGNORECASE,
)
_KV_SECRET_RE = re.compile(
    r"\b(token|api_key|apikey|secret|password|webhook_url)\s*[:=]\s*['\"]?[^\s,;'\"]+",
    re.IGNORECASE,
)
_URL_CREDS_RE = re.compile(r"(https?://)([^:@\s]+):([^@\s]+)@")
_PROVIDER_TOKEN_RE = re.compile(
    r"\b(?:gsk_[A-Za-z0-9_\-]{10,}|fc-[A-Za-z0-9_\-]{10,}|ghp_[A-Za-z0-9_]{10,}|github_pat_[A-Za-z0-9_]{10,}|ntn_[A-Za-z0-9_]{10,}|secret_[A-Za-z0-9_]{10,})\b"
)
_SLACK_WEBHOOK_RE = re.compile(r"https://hooks\.slack\.com/services/[^\s]+")


def sanitize_error_message(
    message: Optional[str], max_length: int = 500
) -> Optional[str]:
    """Redact credentials, tokens, and sensitive query parameters from error strings."""
    if not message:
        return message
    cleaned = _BEARER_RE.sub(r"\1***", str(message))
    cleaned = _QUERY_SECRET_RE.sub(r"\1***", cleaned)
    cleaned = _KV_SECRET_RE.sub(r"\1=***", cleaned)
    cleaned = _URL_CREDS_RE.sub(r"\1***:***@", cleaned)
    cleaned = _SLACK_WEBHOOK_RE.sub("https://hooks.slack.com/services/***", cleaned)
    cleaned = _PROVIDER_TOKEN_RE.sub("***", cleaned)
    if len(cleaned) > max_length:
        return cleaned[: max_length - 3] + "..."
    return cleaned


class WorkflowExecutionError(RuntimeError):
    """Raised when workflow execution fails or encounters an unsupported node."""


_MISSING = object()
_CONTEXT_PATH_ALIASES = {
    "site_url": "site.url",
    "change_summary": "analysis.summary",
}


def _lookup_path_with_alias(context: dict[str, Any], path: str) -> Any:
    def _walk(target_path: str) -> Any:
        current: Any = context
        for part in target_path.split("."):
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                return _MISSING
        return current

    val = _walk(path)
    if val is _MISSING and path in _CONTEXT_PATH_ALIASES:
        val = _walk(_CONTEXT_PATH_ALIASES[path])
    return val


def _resolve_path(context: dict[str, Any], path: str) -> Any:
    val = _lookup_path_with_alias(context, path)
    return None if val is _MISSING else val


def _render_value(
    value: Any, context: dict[str, Any], *, node_id: Optional[str] = None
) -> Any:
    if isinstance(value, str):
        def _replace(match: re.Match[str]) -> str:
            var_name = match.group(1)
            resolved = _lookup_path_with_alias(context, var_name)
            if resolved is _MISSING or resolved is None:
                where = f" in node {node_id!r}" if node_id else ""
                raise WorkflowExecutionError(
                    f"Unresolved template variable {var_name!r}{where}"
                )
            return str(resolved)
        return _TEMPLATE_RE.sub(_replace, value)
    if isinstance(value, dict):
        return {k: _render_value(v, context, node_id=node_id) for k, v in value.items()}
    if isinstance(value, list):
        return [_render_value(v, context, node_id=node_id) for v in value]
    return value


class WorkflowRunner:
    """Executes a validated WorkflowDefinition against a persisted WorkflowRun."""

    def __init__(
        self,
        db: Session,
        definition: WorkflowDefinition,
        workflow_run: WorkflowRun,
        registry: Optional[ActionHandlerRegistry] = None,
        llm_router: Optional[LLMRouter] = None,
    ):
        self.db = db
        self.definition = definition
        self.workflow_run = workflow_run
        self.registry = registry or build_default_registry()
        self.llm_router = llm_router

    def _start_heartbeat(self, interval_seconds: float = 60.0) -> tuple[threading.Event, Optional[threading.Thread]]:
        stop_event = threading.Event()
        bind = self.db.get_bind()
        if bind is None:
            return stop_event, None
        from sqlalchemy.orm import sessionmaker

        HB_Session = sessionmaker(bind=bind, autocommit=False, autoflush=False)
        run_pk = self.workflow_run.id

        def _beat():
            while not stop_event.wait(interval_seconds):
                hb_db = HB_Session()
                try:
                    hb_db.query(WorkflowRun).filter(
                        WorkflowRun.id == run_pk,
                        WorkflowRun.status == WorkflowRunStatus.RUNNING.value,
                    ).update(
                        {WorkflowRun.updated_at: datetime.utcnow()},
                        synchronize_session=False,
                    )
                    hb_db.commit()
                except Exception:
                    hb_db.rollback()
                finally:
                    hb_db.close()

        thread = threading.Thread(target=_beat, daemon=True)
        thread.start()
        return stop_event, thread

    def run(
        self,
        initial_context: Optional[dict[str, Any]] = None,
        *,
        already_claimed: bool = False,
    ) -> WorkflowRun:
        validate_workflow(self.definition)

        now = datetime.utcnow()
        state, reason = _evaluate_run_lifecycle(self.db, self.workflow_run)
        if state == "cancelled":
            self.workflow_run.status = WorkflowRunStatus.CANCELLED.value
            self.workflow_run.error_message = reason or "Workflow run cancelled"
            self.workflow_run.completed_at = now
            self.workflow_run.current_node_id = None
            self.db.commit()
            return self.workflow_run

        if not already_claimed:
            claimed = (
                self.db.query(WorkflowRun)
                .filter(
                    WorkflowRun.id == self.workflow_run.id,
                    WorkflowRun.status.in_(
                        [
                            WorkflowRunStatus.PENDING.value,
                            WorkflowRunStatus.FAILED.value,
                        ]
                    ),
                )
                .update(
                    {
                        WorkflowRun.status: WorkflowRunStatus.RUNNING.value,
                        WorkflowRun.started_at: self.workflow_run.started_at or now,
                        WorkflowRun.updated_at: now,
                    },
                    synchronize_session=False,
                )
            )
            self.db.commit()
            if not claimed:
                self.db.refresh(self.workflow_run)
                raise WorkflowExecutionError(
                    f"WorkflowRun {self.workflow_run.run_id} is not claimable (status={self.workflow_run.status!r})"
                )
            self.db.refresh(self.workflow_run)

        context: dict[str, Any] = dict(self.workflow_run.context_json or {})
        if initial_context:
            for k, v in initial_context.items():
                if k not in (
                    "authorized_user_id",
                    "user_id",
                    "run_id",
                    "trigger_type",
                    "workflow",
                ):
                    context[k] = v
        started_iso = (self.workflow_run.started_at or now).isoformat()
        context["run_id"] = self.workflow_run.run_id
        context["trigger_type"] = self.workflow_run.trigger_type
        context["workflow"] = {
            "id": self.workflow_run.workflow_id,
            "version_id": self.workflow_run.workflow_version_id,
            "run_id": self.workflow_run.run_id,
            "trigger_type": self.workflow_run.trigger_type,
            "started_at": started_iso,
        }
        context.setdefault("nodes", {})

        site_id = self._resolve_authorized_site_id(context)
        if site_id is not None:
            site = (
                self.db.query(MonitorSite)
                .filter(
                    MonitorSite.id == site_id,
                    MonitorSite.user_id == self.workflow_run.user_id,
                )
                .first()
            )
            if site is not None:
                existing_site = context.get("site")
                site_ctx = dict(existing_site) if isinstance(existing_site, dict) else {}
                site_ctx["id"] = site.id
                site_ctx["url"] = site.url or site.instruction
                site_ctx["instruction"] = site.instruction
                context["site"] = site_ctx

        self.workflow_run.context_json = context
        self.db.commit()

        node_map: dict[str, WorkflowNode] = {n.id: n for n in self.definition.nodes}
        edges_by_source = defaultdict(list)
        in_degree = {n.id: 0 for n in self.definition.nodes}
        for edge in self.definition.edges:
            edges_by_source[edge.source].append(edge)
            in_degree[edge.target] += 1

        queue = [nid for nid, deg in in_degree.items() if deg == 0]
        visited: set[str] = set()
        stop_hb, hb_thread = self._start_heartbeat()

        try:
            while queue:
                state, reason = _evaluate_run_lifecycle(self.db, self.workflow_run)
                if state == "cancelled":
                    self.workflow_run.status = WorkflowRunStatus.CANCELLED.value
                    self.workflow_run.error_message = reason or "Workflow run cancelled"
                    self.workflow_run.completed_at = datetime.utcnow()
                    self.workflow_run.current_node_id = None
                    self.db.commit()
                    return self.workflow_run
                if state == "paused":
                    self.workflow_run.status = WorkflowRunStatus.WAITING.value
                    self.workflow_run.resume_at = datetime.utcnow()
                    self.workflow_run.current_node_id = None
                    self.workflow_run.error_message = reason
                    self.db.commit()
                    return self.workflow_run

                node_id = queue.pop(0)
                if node_id in visited:
                    continue
                visited.add(node_id)
                node = node_map[node_id]

                self.workflow_run.current_node_id = node_id
                self.db.commit()

                output, branch, paused = self._execute_node(
                    node, context, site_id, node_map
                )
                if paused:
                    return self.workflow_run

                context["nodes"][node.id] = output
                self.workflow_run.context_json = context
                self.db.commit()

                for edge in edges_by_source.get(node.id, []):
                    if edge.branch is None or edge.branch == branch:
                        queue.append(edge.target)

            state, reason = _evaluate_run_lifecycle(self.db, self.workflow_run)
            if state == "cancelled":
                self.workflow_run.status = WorkflowRunStatus.CANCELLED.value
                self.workflow_run.error_message = reason or "Workflow run cancelled"
                self.workflow_run.completed_at = datetime.utcnow()
                self.workflow_run.current_node_id = None
                self.db.commit()
                return self.workflow_run

            completed_at = datetime.utcnow()
            self.db.execute(
                update(WorkflowRun)
                .where(
                    WorkflowRun.id == self.workflow_run.id,
                    WorkflowRun.status == WorkflowRunStatus.RUNNING.value,
                )
                .values(
                    status=WorkflowRunStatus.COMPLETED.value,
                    completed_at=completed_at,
                    current_node_id=None,
                    updated_at=completed_at,
                )
            )
            self.db.commit()
            self.db.refresh(self.workflow_run)
            return self.workflow_run

        except Exception as exc:
            self.db.rollback()
            self.workflow_run.status = WorkflowRunStatus.FAILED.value
            self.workflow_run.error_message = sanitize_error_message(str(exc))
            self.workflow_run.completed_at = datetime.utcnow()
            self.db.commit()
            raise
        finally:
            stop_hb.set()
            if hb_thread is not None:
                hb_thread.join(timeout=1.0)

    def _resolve_authorized_site_id(self, context: dict[str, Any]) -> Optional[int]:
        site_id = self.definition.trigger.site_id or context.get("site_id")
        if site_id is None:
            return None
        site = (
            self.db.query(MonitorSite)
            .filter(
                MonitorSite.id == site_id,
                MonitorSite.user_id == self.workflow_run.user_id,
            )
            .first()
        )
        if site is None:
            raise WorkflowExecutionError(
                f"Site {site_id} not found or not owned by workflow user"
            )
        return site.id

    def _execute_node(
        self,
        node: WorkflowNode,
        context: dict[str, Any],
        site_id: Optional[int],
        node_map: dict[str, WorkflowNode],
    ) -> tuple[dict[str, Any], Optional[str], bool]:
        node_run = (
            self.db.query(WorkflowNodeRun)
            .filter(
                WorkflowNodeRun.workflow_run_id == self.workflow_run.id,
                WorkflowNodeRun.node_id == node.id,
            )
            .first()
        )
        if node_run and node_run.status == WorkflowNodeRunStatus.COMPLETED.value:
            output = dict(node_run.output_json or {})
            branch = output.get("_branch")
            return output, branch, False

        if node_run is None:
            node_run = WorkflowNodeRun(
                workflow_run_id=self.workflow_run.id,
                node_id=node.id,
                node_type=node.type,
                status=WorkflowNodeRunStatus.RUNNING.value,
                input_json={"context_keys": sorted(context.keys())},
                attempt_count=1,
                started_at=datetime.utcnow(),
            )
            self.db.add(node_run)
        else:
            node_run.status = WorkflowNodeRunStatus.RUNNING.value
            node_run.attempt_count += 1
            node_run.started_at = datetime.utcnow()
            node_run.error_message = None
        self.db.commit()

        try:
            branch: Optional[str] = None
            if isinstance(node, ConditionNode):
                matched = evaluate_expression(node.expression, context)
                branch = "true" if matched else "false"
                output = {"matched": matched, "_branch": branch}
            elif isinstance(node, TransformNode):
                output = {
                    target_key: _resolve_path(context, source_path)
                    for target_key, source_path in node.mappings.items()
                }
            elif isinstance(node, ActionNode):
                handler = self.registry.get(node.handler)
                if handler is None:
                    raise WorkflowExecutionError(
                        f"Action handler {node.handler!r} is not registered"
                    )
                payload = _render_value(node.payload_template, context, node_id=node.id)
                proposed = ProposedAction(
                    type=node.handler,
                    description=f"Workflow {self.workflow_run.run_id} node {node.id}",
                    payload=payload,
                    risk_score=handler.risk_score,
                )
                action_run_id = f"{self.workflow_run.run_id}:{node.id}"
                result = ActionExecutionService.execute(
                    self.db,
                    handler,
                    proposed,
                    run_id=action_run_id,
                    site_id=site_id,
                    authorized_user_id=self.workflow_run.user_id,
                )
                execution = (
                    self.db.query(ActionExecution)
                    .filter(
                        ActionExecution.run_id == action_run_id,
                        ActionExecution.action_type == node.handler,
                    )
                    .first()
                )
                if execution is not None:
                    node_run.action_execution_id = execution.id
                if not result.success:
                    raise WorkflowExecutionError(
                        f"Action {node.handler!r} failed: {result.message}"
                    )
                output = {
                    "success": result.success,
                    "message": result.message,
                    "output": result.output,
                }
            elif isinstance(node, ApprovalNode):
                if site_id is None:
                    raise WorkflowExecutionError(
                        f"Approval node {node.id!r} requires a site_id"
                    )
                action_node = node_map.get(node.action_node_id)
                if not isinstance(action_node, ActionNode):
                    raise WorkflowExecutionError(
                        f"Approval node {node.id!r} references invalid action_node_id {node.action_node_id!r}"
                    )
                handler = self.registry.get(action_node.handler)
                if handler is None:
                    raise WorkflowExecutionError(
                        f"Action handler {action_node.handler!r} is not registered"
                    )
                actor = self.db.query(User).filter(User.id == self.workflow_run.user_id).first()
                site = self.db.query(MonitorSite).filter(MonitorSite.id == site_id).first()
                if actor is None or site is None:
                    raise WorkflowExecutionError("Workflow actor or site not found")
                payload = _render_value(action_node.payload_template, context, node_id=node.id)
                proposed = ProposedAction(
                    type=action_node.handler,
                    description=f"Workflow {self.workflow_run.run_id} node {node.id}",
                    payload=payload,
                    risk_score=handler.risk_score,
                )
                approval_req = ApprovalService(self.db, self.registry).create_pending(
                    actor,
                    site,
                    run_id=f"{self.workflow_run.run_id}:{node.id}",
                    proposal=proposed,
                )
                node_run.approval_request_id = approval_req.id
                node_run.status = WorkflowNodeRunStatus.WAITING.value
                self.workflow_run.status = WorkflowRunStatus.WAITING.value
                self.workflow_run.current_node_id = node.id
                self.db.commit()
                return {}, None, True
            elif isinstance(node, WaitNode):
                resume_at = datetime.utcnow() + timedelta(seconds=node.delay_seconds)
                node_run.status = WorkflowNodeRunStatus.WAITING.value
                self.workflow_run.status = WorkflowRunStatus.WAITING.value
                self.workflow_run.resume_at = resume_at
                self.workflow_run.current_node_id = node.id
                self.db.commit()
                return {}, None, True
            elif isinstance(node, AIOperationNode):
                output = self._execute_ai_node(node, context)
            else:
                raise WorkflowExecutionError(
                    f"Node type {node.type!r} is not supported in this runner"
                )

            node_run.status = WorkflowNodeRunStatus.COMPLETED.value
            node_run.output_json = output
            node_run.completed_at = datetime.utcnow()
            self.db.commit()
            return output, branch, False

        except Exception as exc:
            self.db.rollback()
            persisted = (
                self.db.query(WorkflowNodeRun)
                .filter(
                    WorkflowNodeRun.workflow_run_id == self.workflow_run.id,
                    WorkflowNodeRun.node_id == node.id,
                )
                .first()
            )
            if persisted is not None:
                persisted.status = WorkflowNodeRunStatus.FAILED.value
                persisted.error_message = sanitize_error_message(str(exc))
                persisted.completed_at = datetime.utcnow()
                self.db.commit()
            raise

    def _execute_ai_node(
        self, node: AIOperationNode, context: dict[str, Any]
    ) -> dict[str, Any]:
        prompt = _render_value(node.prompt_template, context, node_id=node.id)
        router = self.llm_router or LLMRouter.from_settings()
        system_msg = (
            "Return only valid JSON."
            if node.operation in ("classify", "extract")
            else "Provide a concise, accurate summary."
        )
        try:
            raw = router.chat_text(
                [
                    {"role": "system", "content": system_msg},
                    {"role": "user", "content": str(prompt)},
                ],
                TaskProfile(name="analyze", complexity="simple"),
            )
        except (LLMError, TimeoutError) as exc:
            raise WorkflowExecutionError(f"AI operation failed: {exc}") from exc
        except Exception as exc:
            raise WorkflowExecutionError(f"AI operation error: {exc}") from exc

        text = (raw or "").strip()
        if not text:
            raise WorkflowExecutionError("AI operation returned empty response")

        if node.operation == "summarize" and not node.output_schema:
            return {"summary": text}

        if text.startswith("```"):
            text = text.split("```")[1].removeprefix("json").strip()
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise WorkflowExecutionError(f"AI operation returned invalid JSON: {exc}") from exc

        if not isinstance(parsed, dict):
            raise WorkflowExecutionError("AI operation JSON output must be an object")

        if isinstance(node.output_schema, dict):
            try:
                parsed = validate_ai_output(parsed, node.output_schema)
            except (ValueError, ValidationError) as exc:
                raise WorkflowExecutionError(
                    f"AI operation output failed schema validation: {exc}"
                ) from exc
        return parsed


def resume_workflow_from_approval(
    db: Session,
    approval_request_id: int,
    registry: Optional[ActionHandlerRegistry] = None,
) -> Optional[WorkflowRun]:
    """Resume a waiting WorkflowRun after its ApprovalRequest is resolved."""
    node_run = (
        db.query(WorkflowNodeRun)
        .filter(WorkflowNodeRun.approval_request_id == approval_request_id)
        .first()
    )
    if node_run is None:
        return None

    workflow_run = (
        db.query(WorkflowRun)
        .filter(WorkflowRun.id == node_run.workflow_run_id)
        .first()
    )
    approval_req = (
        db.query(ApprovalRequest)
        .filter(ApprovalRequest.id == approval_request_id)
        .first()
    )
    if workflow_run is None or approval_req is None:
        return None

    # Idempotency: only resume if both node_run and workflow_run are waiting
    if (
        node_run.status != WorkflowNodeRunStatus.WAITING.value
        or workflow_run.status != WorkflowRunStatus.WAITING.value
    ):
        return workflow_run

    version = (
        db.query(WorkflowVersion)
        .filter(WorkflowVersion.id == workflow_run.workflow_version_id)
        .first()
    )
    if version is None:
        return workflow_run

    wf_def = WorkflowDefinition.model_validate(version.definition_json)
    node_def = next((n for n in wf_def.nodes if n.id == node_run.node_id), None)

    if approval_req.status == "approved":
        output = {
            "approved": True,
            "output": approval_req.output,
            "_branch": "approved",
        }
        node_run.status = WorkflowNodeRunStatus.COMPLETED.value
        node_run.output_json = output
        node_run.completed_at = datetime.utcnow()

        # ApprovalService.approve() already executed the target ActionNode; mark it completed
        # so WorkflowRunner does not execute the action twice.
        if isinstance(node_def, ApprovalNode):
            action_nr = (
                db.query(WorkflowNodeRun)
                .filter(
                    WorkflowNodeRun.workflow_run_id == workflow_run.id,
                    WorkflowNodeRun.node_id == node_def.action_node_id,
                )
                .first()
            )
            if action_nr is None:
                action_node = next(
                    (n for n in wf_def.nodes if n.id == node_def.action_node_id), None
                )
                action_nr = WorkflowNodeRun(
                    workflow_run_id=workflow_run.id,
                    node_id=node_def.action_node_id,
                    node_type=action_node.type if action_node else "action",
                    status=WorkflowNodeRunStatus.COMPLETED.value,
                    output_json={
                        "executed_via_approval": True,
                        "output": approval_req.output,
                    },
                    attempt_count=1,
                    started_at=datetime.utcnow(),
                    completed_at=datetime.utcnow(),
                )
                db.add(action_nr)
            else:
                action_nr.status = WorkflowNodeRunStatus.COMPLETED.value
                action_nr.output_json = {
                    "executed_via_approval": True,
                    "output": approval_req.output,
                }
                action_nr.completed_at = datetime.utcnow()

        ctx = dict(workflow_run.context_json or {})
        ctx.setdefault("nodes", {})[node_run.node_id] = output
        workflow_run.context_json = ctx
        workflow_run.status = WorkflowRunStatus.PENDING.value
        db.commit()
        return WorkflowRunner(db, wf_def, workflow_run, registry=registry).run()

    if approval_req.status in ("rejected", "expired", "failed"):
        has_rejected_branch = any(
            e.source == node_run.node_id and e.branch == "rejected"
            for e in wf_def.edges
        )
        if has_rejected_branch:
            output = {
                "approved": False,
                "status": approval_req.status,
                "_branch": "rejected",
            }
            node_run.status = WorkflowNodeRunStatus.COMPLETED.value
            node_run.output_json = output
            node_run.completed_at = datetime.utcnow()
            ctx = dict(workflow_run.context_json or {})
            ctx.setdefault("nodes", {})[node_run.node_id] = output
            workflow_run.context_json = ctx
            workflow_run.status = WorkflowRunStatus.PENDING.value
            db.commit()
            return WorkflowRunner(db, wf_def, workflow_run, registry=registry).run()

        node_run.status = WorkflowNodeRunStatus.FAILED.value
        node_run.error_message = f"Approval {approval_req.status}"
        node_run.completed_at = datetime.utcnow()
        workflow_run.status = WorkflowRunStatus.FAILED.value
        workflow_run.error_message = f"Approval {approval_req.status}"
        workflow_run.completed_at = datetime.utcnow()
        db.commit()
        return workflow_run

    return workflow_run


def reconcile_stale_workflow_runs(
    db: Session,
    *,
    now: Optional[datetime] = None,
    lease_seconds: int = 300,
) -> int:
    """Mark stale 'running' WorkflowRuns and their active nodes as failed without blind replay."""
    current_time = now or datetime.utcnow()
    cutoff = current_time - timedelta(seconds=lease_seconds)
    stale_ids = [
        row.id
        for row in (
            db.query(WorkflowRun.id)
            .filter(
                WorkflowRun.status == WorkflowRunStatus.RUNNING.value,
                WorkflowRun.updated_at < cutoff,
            )
            .all()
        )
    ]
    reconciled = 0
    for run_id in stale_ids:
        claimed = (
            db.query(WorkflowRun)
            .filter(
                WorkflowRun.id == run_id,
                WorkflowRun.status == WorkflowRunStatus.RUNNING.value,
                WorkflowRun.updated_at < cutoff,
            )
            .update(
                {
                    WorkflowRun.status: WorkflowRunStatus.FAILED.value,
                    WorkflowRun.error_message: "Workflow execution lease expired (stale running state)",
                    WorkflowRun.completed_at: current_time,
                    WorkflowRun.updated_at: current_time,
                },
                synchronize_session=False,
            )
        )
        if not claimed:
            db.commit()
            continue
        active_nodes = (
            db.query(WorkflowNodeRun)
            .filter(
                WorkflowNodeRun.workflow_run_id == run_id,
                WorkflowNodeRun.status == WorkflowNodeRunStatus.RUNNING.value,
            )
            .all()
        )
        for nr in active_nodes:
            nr.status = WorkflowNodeRunStatus.FAILED.value
            nr.completed_at = current_time
            nr.error_message = (
                "Action interrupted; check ActionExecution outcome before retrying"
                if nr.node_type == "action" or nr.action_execution_id is not None
                else "Node interrupted by process crash"
            )
        db.commit()
        reconciled += 1
    return reconciled


def _evaluate_run_lifecycle(
    db: Session, workflow_run: WorkflowRun
) -> tuple[str, Optional[str]]:
    """Determine whether a WorkflowRun may proceed, must pause, or was cancelled."""
    current_status = (
        db.query(WorkflowRun.status)
        .filter(WorkflowRun.id == workflow_run.id)
        .scalar()
    )
    if current_status == WorkflowRunStatus.CANCELLED.value:
        return "cancelled", workflow_run.error_message or "Workflow run was cancelled"

    wf_def = (
        db.query(WorkflowDefinitionModel)
        .filter(WorkflowDefinitionModel.id == workflow_run.workflow_id)
        .first()
    )
    if wf_def is None or not wf_def.enabled:
        return "cancelled", "Workflow definition is disabled"

    if workflow_run.trigger_type == "site_change" and wf_def.site_id is not None:
        site = db.query(MonitorSite).filter(MonitorSite.id == wf_def.site_id).first()
        if site is None or not site.active or site.archived_at is not None:
            return "cancelled", "Monitor site is inactive"

    if workflow_run.trigger_type != "manual":
        if is_global_automation_paused(db):
            return "paused", "Platform global automation pause is active"
        owner = db.query(User).filter(User.id == workflow_run.user_id).first()
        if owner is not None and owner.automation_paused:
            return "paused", "Global automation pause is active"

    return "proceed", None


def process_due_workflow_waits(
    db: Optional[Session] = None,
    *,
    now: Optional[datetime] = None,
    limit: int = 50,
    registry: Optional[ActionHandlerRegistry] = None,
) -> int:
    """Claim and resume waiting WorkflowRuns whose resume_at <= now."""
    owns_session = db is None
    session = db or SessionLocal()
    current_time = now or datetime.utcnow()
    processed = 0
    try:
        global_paused = is_global_automation_paused(session)
        if not global_paused:
            reconcile_stale_workflow_runs(session, now=current_time)

        wait_query = session.query(WorkflowRun.id).filter(
            WorkflowRun.status == WorkflowRunStatus.WAITING.value,
            WorkflowRun.resume_at.is_not(None),
            WorkflowRun.resume_at <= current_time,
        )
        if global_paused:
            # Skip automatic waiting batches while globally paused; allow manual runs only.
            wait_query = wait_query.filter(WorkflowRun.trigger_type == "manual")

        due_ids = [
            row.id
            for row in wait_query.order_by(WorkflowRun.resume_at.asc()).limit(limit).all()
        ]
        if not due_ids:
            return 0
        session.commit()

        for run_id in due_ids:
            wf_run = session.query(WorkflowRun).filter(WorkflowRun.id == run_id).first()
            if wf_run is None:
                continue
            state, reason = _evaluate_run_lifecycle(session, wf_run)
            if state == "cancelled":
                session.query(WorkflowRun).filter(
                    WorkflowRun.id == run_id,
                    WorkflowRun.status == WorkflowRunStatus.WAITING.value,
                ).update(
                    {
                        WorkflowRun.status: WorkflowRunStatus.CANCELLED.value,
                        WorkflowRun.resume_at: None,
                        WorkflowRun.completed_at: current_time,
                        WorkflowRun.updated_at: current_time,
                        WorkflowRun.error_message: reason,
                    },
                    synchronize_session=False,
                )
                session.commit()
                continue
            if state == "paused":
                continue

            claimed = (
                session.query(WorkflowRun)
                .filter(
                    WorkflowRun.id == run_id,
                    WorkflowRun.status == WorkflowRunStatus.WAITING.value,
                    WorkflowRun.resume_at.is_not(None),
                    WorkflowRun.resume_at <= current_time,
                )
                .update(
                    {
                        WorkflowRun.status: WorkflowRunStatus.RUNNING.value,
                        WorkflowRun.resume_at: None,
                        WorkflowRun.updated_at: current_time,
                    },
                    synchronize_session=False,
                )
            )
            session.commit()
            if not claimed:
                continue

            workflow_run = session.query(WorkflowRun).filter(WorkflowRun.id == run_id).first()
            if workflow_run is None:
                continue

            if workflow_run.current_node_id:
                node_run = (
                    session.query(WorkflowNodeRun)
                    .filter(
                        WorkflowNodeRun.workflow_run_id == workflow_run.id,
                        WorkflowNodeRun.node_id == workflow_run.current_node_id,
                        WorkflowNodeRun.status == WorkflowNodeRunStatus.WAITING.value,
                    )
                    .first()
                )
                if node_run is not None:
                    node_run.status = WorkflowNodeRunStatus.COMPLETED.value
                    node_run.output_json = {"resumed_at": current_time.isoformat()}
                    node_run.completed_at = current_time
                    session.commit()

            version = (
                session.query(WorkflowVersion)
                .filter(WorkflowVersion.id == workflow_run.workflow_version_id)
                .first()
            )
            if version is None:
                continue
            wf_def = WorkflowDefinition.model_validate(version.definition_json)
            try:
                WorkflowRunner(session, wf_def, workflow_run, registry=registry).run(
                    already_claimed=True
                )
                processed += 1
            except Exception:
                logger.exception("Failed to resume waiting workflow run %s", workflow_run.run_id)
        return processed
    finally:
        if owns_session:
            session.close()


def process_pending_workflow_runs(
    db: Optional[Session] = None,
    *,
    limit: int = 50,
    registry: Optional[ActionHandlerRegistry] = None,
) -> int:
    """Atomically claim and execute pending WorkflowRuns in bounded batches."""
    owns_session = db is None
    session = db or SessionLocal()
    now = datetime.utcnow()
    processed = 0
    try:
        global_paused = is_global_automation_paused(session)
        if not global_paused:
            reconcile_stale_workflow_runs(session, now=now)

        pending_query = session.query(WorkflowRun.id).filter(
            WorkflowRun.status == WorkflowRunStatus.PENDING.value
        )
        if global_paused:
            # Skip automatic pending batches while globally paused; allow manual runs only.
            pending_query = pending_query.filter(WorkflowRun.trigger_type == "manual")

        pending_ids = [
            row.id
            for row in pending_query.order_by(WorkflowRun.created_at.asc()).limit(limit).all()
        ]
        if not pending_ids:
            return 0
        session.commit()

        for run_id in pending_ids:
            wf_run = session.query(WorkflowRun).filter(WorkflowRun.id == run_id).first()
            if wf_run is None:
                continue
            state, reason = _evaluate_run_lifecycle(session, wf_run)
            if state == "cancelled":
                session.query(WorkflowRun).filter(
                    WorkflowRun.id == run_id,
                    WorkflowRun.status == WorkflowRunStatus.PENDING.value,
                ).update(
                    {
                        WorkflowRun.status: WorkflowRunStatus.CANCELLED.value,
                        WorkflowRun.completed_at: now,
                        WorkflowRun.updated_at: now,
                        WorkflowRun.error_message: reason,
                    },
                    synchronize_session=False,
                )
                session.commit()
                continue
            if state == "paused":
                continue

            claimed = (
                session.query(WorkflowRun)
                .filter(
                    WorkflowRun.id == run_id,
                    WorkflowRun.status == WorkflowRunStatus.PENDING.value,
                )
                .update(
                    {
                        WorkflowRun.status: WorkflowRunStatus.RUNNING.value,
                        WorkflowRun.started_at: now,
                        WorkflowRun.updated_at: now,
                    },
                    synchronize_session=False,
                )
            )
            session.commit()
            if not claimed:
                continue

            workflow_run = session.query(WorkflowRun).filter(WorkflowRun.id == run_id).first()
            if workflow_run is None:
                continue
            version = (
                session.query(WorkflowVersion)
                .filter(WorkflowVersion.id == workflow_run.workflow_version_id)
                .first()
            )
            if version is None:
                continue
            wf_def = WorkflowDefinition.model_validate(version.definition_json)
            try:
                WorkflowRunner(session, wf_def, workflow_run, registry=registry).run(
                    already_claimed=True
                )
            except Exception:
                logger.exception("Pending workflow run %s failed", workflow_run.run_id)
            processed += 1
        return processed
    finally:
        if owns_session:
            session.close()
