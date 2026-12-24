"""Backend-authoritative workflow context variable catalog and template validator."""

from collections import deque
import re
from typing import Any, Optional

from core.workflow.schema import (
    AIOperationNode,
    ActionNode,
    ApprovalNode,
    ConditionNode,
    TransformNode,
    WorkflowDefinition,
    WorkflowNode,
)

TEMPLATE_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")
ANY_MUSTACHE_RE = re.compile(r"\{\{.*?\}\}")
UNCLOSED_OPEN_RE = re.compile(r"\{\{(?![^}]*\}\})")

CONTEXT_PATH_ALIASES: dict[str, str] = {
    "site_url": "site.url",
    "change_summary": "analysis.summary",
}


def _humanize_node_label(node_id: str) -> str:
    return " ".join(part.capitalize() for part in node_id.replace("-", "_").split("_") if part)


def _humanize_field(field: str) -> str:
    return " ".join(part.capitalize() for part in field.replace("-", "_").split("_") if part)


def _upstream_node_ids(definition: WorkflowDefinition, target_node_id: str) -> list[str]:
    """Return node IDs strictly upstream of target_node_id in definition order."""
    parents: dict[str, list[str]] = {n.id: [] for n in definition.nodes}
    for edge in definition.edges:
        if edge.target in parents and edge.source in parents:
            parents[edge.target].append(edge.source)

    ancestors: set[str] = set()
    queue = deque(parents.get(target_node_id, []))
    while queue:
        cur = queue.popleft()
        if cur in ancestors or cur == target_node_id:
            continue
        ancestors.add(cur)
        for p in parents.get(cur, []):
            if p not in ancestors:
                queue.append(p)

    return [n.id for n in definition.nodes if n.id in ancestors]


def _node_output_variables(node: WorkflowNode) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return (variable_descriptors, sample_output) supported by WorkflowRunner for a node."""
    node_label = _humanize_node_label(node.id)
    entries: list[dict[str, Any]] = []
    sample: dict[str, Any] = {}

    if isinstance(node, AIOperationNode):
        schema = node.output_schema if isinstance(node.output_schema, dict) else None
        props = schema.get("properties") if schema else None
        if isinstance(props, dict) and props:
            for prop_name, prop_cfg in props.items():
                title = (
                    prop_cfg.get("title")
                    if isinstance(prop_cfg, dict) and isinstance(prop_cfg.get("title"), str)
                    else _humanize_field(prop_name)
                )
                enum_vals = (
                    prop_cfg.get("enum")
                    if isinstance(prop_cfg, dict) and isinstance(prop_cfg.get("enum"), list)
                    else None
                )
                sample_val: Any = f"Sample {title.lower()}"
                if enum_vals:
                    sample_val = enum_vals[0]
                elif prop_name == "summary":
                    sample_val = "Enterprise plan price decreased from $99/mo to $79/mo."
                elif prop_name == "business_impact":
                    sample_val = "Increased price competitiveness on flagship tier."
                elif prop_name == "recommended_action":
                    sample_val = "Review pricing positioning and notify sales team."

                sample[prop_name] = sample_val
                entries.append(
                    {
                        "path": f"nodes.{node.id}.{prop_name}",
                        "token": f"{{{{nodes.{node.id}.{prop_name}}}}}",
                        "category": "Previous Node Outputs",
                        "group": node_label,
                        "node_id": node.id,
                        "label": f"{node_label} → {title}",
                        "short_label": title,
                        "type": prop_cfg.get("type", "string") if isinstance(prop_cfg, dict) else "string",
                        "description": f"Output field '{prop_name}' from AI node '{node.id}'",
                    }
                )
            return entries, sample

        required = schema.get("required") if schema else None
        if isinstance(required, list) and required:
            for field_name in required:
                title = _humanize_field(str(field_name))
                sample[str(field_name)] = f"Sample {title.lower()}"
                entries.append(
                    {
                        "path": f"nodes.{node.id}.{field_name}",
                        "token": f"{{{{nodes.{node.id}.{field_name}}}}}",
                        "category": "Previous Node Outputs",
                        "group": node_label,
                        "node_id": node.id,
                        "label": f"{node_label} → {title}",
                        "short_label": title,
                        "type": "string",
                        "description": f"Required output field '{field_name}' from AI node '{node.id}'",
                    }
                )
            return entries, sample

        if node.operation == "summarize":
            sample["summary"] = "Concise AI-generated summary of the website change."
            entries.append(
                {
                    "path": f"nodes.{node.id}.summary",
                    "token": f"{{{{nodes.{node.id}.summary}}}}",
                    "category": "Previous Node Outputs",
                    "group": node_label,
                    "node_id": node.id,
                    "label": f"{node_label} → Summary",
                    "short_label": "Summary",
                    "type": "string",
                    "description": f"Summary text returned by AI summarize node '{node.id}'",
                }
            )
            return entries, sample

        # Unstructured classify/extract without output_schema: dynamic keys only
        return entries, sample

    if isinstance(node, TransformNode):
        for target_key, source_path in node.mappings.items():
            title = _humanize_field(target_key)
            sample[target_key] = f"Mapped ({source_path})"
            entries.append(
                {
                    "path": f"nodes.{node.id}.{target_key}",
                    "token": f"{{{{nodes.{node.id}.{target_key}}}}}",
                    "category": "Previous Node Outputs",
                    "group": node_label,
                    "node_id": node.id,
                    "label": f"{node_label} → {title}",
                    "short_label": title,
                    "type": "any",
                    "description": f"Mapped from '{source_path}' by transform node '{node.id}'",
                }
            )
        return entries, sample

    if isinstance(node, ConditionNode):
        sample["matched"] = True
        entries.append(
            {
                "path": f"nodes.{node.id}.matched",
                "token": f"{{{{nodes.{node.id}.matched}}}}",
                "category": "Previous Node Outputs",
                "group": node_label,
                "node_id": node.id,
                "label": f"{node_label} → Matched",
                "short_label": "Matched",
                "type": "boolean",
                "description": f"Boolean condition result from node '{node.id}'",
            }
        )
        return entries, sample

    if isinstance(node, ActionNode):
        sample["success"] = True
        sample["message"] = f"Action {node.handler} completed"
        for field_name, title, val_type, desc in [
            ("success", "Success", "boolean", f"Execution status of action node '{node.id}'"),
            ("message", "Message", "string", f"Status message returned by action node '{node.id}'"),
        ]:
            entries.append(
                {
                    "path": f"nodes.{node.id}.{field_name}",
                    "token": f"{{{{nodes.{node.id}.{field_name}}}}}",
                    "category": "Previous Node Outputs",
                    "group": node_label,
                    "node_id": node.id,
                    "label": f"{node_label} → {title}",
                    "short_label": title,
                    "type": val_type,
                    "description": desc,
                }
            )
        return entries, sample

    if isinstance(node, ApprovalNode):
        sample["approved"] = True
        entries.append(
            {
                "path": f"nodes.{node.id}.approved",
                "token": f"{{{{nodes.{node.id}.approved}}}}",
                "category": "Previous Node Outputs",
                "group": node_label,
                "node_id": node.id,
                "label": f"{node_label} → Approved",
                "short_label": "Approved",
                "type": "boolean",
                "description": f"Approval decision from approval node '{node.id}'",
            }
        )
        return entries, sample

    return entries, sample


def build_variable_catalog(
    definition: Optional[WorkflowDefinition] = None,
    *,
    target_node_id: Optional[str] = None,
    site_id: Optional[int] = None,
    site_url: Optional[str] = None,
    site_instruction: Optional[str] = None,
    workflow_id: Optional[int] = None,
) -> dict[str, Any]:
    """Build the authoritative context variable catalog & sample context matching WorkflowRunner."""
    trigger_type = definition.trigger.type if definition else ("site_change" if site_id else "manual")
    effective_site_id = (
        definition.trigger.site_id if (definition and definition.trigger.site_id) else site_id
    )
    has_site = effective_site_id is not None or trigger_type == "site_change"
    is_site_change = trigger_type == "site_change"

    variables: list[dict[str, Any]] = []
    sample_context: dict[str, Any] = {
        "run_id": "wfr-sample-001",
        "trigger_type": trigger_type,
        "workflow": {
            "id": workflow_id or 1,
            "version_id": 1,
            "run_id": "wfr-sample-001",
            "trigger_type": trigger_type,
            "started_at": "2026-12-05T09:00:00",
        },
        "nodes": {},
    }

    if has_site:
        sample_url = site_url or "https://example.com/pricing"
        sample_instruction = site_instruction or "Monitor pricing changes"
        sample_context["site"] = {
            "id": effective_site_id or 1,
            "url": sample_url,
            "instruction": sample_instruction,
        }
        variables.extend(
            [
                {
                    "path": "site.url",
                    "token": "{{site.url}}",
                    "category": "Site",
                    "label": "Site → URL",
                    "short_label": "URL",
                    "type": "string",
                    "description": "URL of the monitored website",
                },
                {
                    "path": "site.id",
                    "token": "{{site.id}}",
                    "category": "Site",
                    "label": "Site → ID",
                    "short_label": "ID",
                    "type": "integer",
                    "description": "Numeric ID of the monitored site",
                },
                {
                    "path": "site.instruction",
                    "token": "{{site.instruction}}",
                    "category": "Site",
                    "label": "Site → Monitoring Instruction",
                    "short_label": "Monitoring Instruction",
                    "type": "string",
                    "description": "Original monitoring instruction configured on the site",
                },
            ]
        )

    if is_site_change:
        sample_context["change_id"] = 42
        sample_context["detected_at"] = "2026-12-05T08:59:55"
        sample_context["change"] = {
            "id": 42,
            "detected_at": "2026-12-05T08:59:55",
            "change_score": 18.5,
            "change_type": "price_drop",
            "severity": "high",
            "summary": "Pro tier price dropped from $99 to $79 (-20.2%)",
        }
        sample_context["analysis"] = {
            "change_type": "price_drop",
            "severity": "high",
            "change_score": 18.5,
            "has_change": True,
            "summary": "Pro tier price dropped from $99 to $79 (-20.2%)",
        }

        variables.extend(
            [
                {
                    "path": "change_id",
                    "token": "{{change_id}}",
                    "category": "Change",
                    "label": "Change → ID",
                    "short_label": "ID",
                    "type": "integer",
                    "description": "Persisted monitor change record ID",
                },
                {
                    "path": "detected_at",
                    "token": "{{detected_at}}",
                    "category": "Change",
                    "label": "Change → Detected At",
                    "short_label": "Detected At",
                    "type": "string",
                    "description": "ISO timestamp when the website change was detected",
                },
                {
                    "path": "change.change_score",
                    "token": "{{change.change_score}}",
                    "category": "Change",
                    "label": "Change → Score",
                    "short_label": "Score",
                    "type": "number",
                    "description": "Numeric magnitude of the detected change",
                },
                {
                    "path": "change.change_type",
                    "token": "{{change.change_type}}",
                    "category": "Change",
                    "label": "Change → Type",
                    "short_label": "Type",
                    "type": "string",
                    "description": "Detected change classification",
                },
                {
                    "path": "change.severity",
                    "token": "{{change.severity}}",
                    "category": "Change",
                    "label": "Change → Severity",
                    "short_label": "Severity",
                    "type": "string",
                    "description": "Initial severity computed by the analyst agent",
                },
                {
                    "path": "change.summary",
                    "token": "{{change.summary}}",
                    "category": "Change",
                    "label": "Change → Diff Summary",
                    "short_label": "Diff Summary",
                    "type": "string",
                    "description": "Summary of the detected diff",
                },
                {
                    "path": "analysis.summary",
                    "token": "{{analysis.summary}}",
                    "category": "Analysis",
                    "label": "Analysis → Summary",
                    "short_label": "Summary",
                    "type": "string",
                    "description": "Semantic summary produced by the monitoring analyst",
                },
                {
                    "path": "analysis.change_type",
                    "token": "{{analysis.change_type}}",
                    "category": "Analysis",
                    "label": "Analysis → Change Type",
                    "short_label": "Change Type",
                    "type": "string",
                    "description": "Change category from the monitoring analyst",
                },
                {
                    "path": "analysis.severity",
                    "token": "{{analysis.severity}}",
                    "category": "Analysis",
                    "label": "Analysis → Severity",
                    "short_label": "Severity",
                    "type": "string",
                    "description": "Severity assigned by the monitoring analyst",
                },
                {
                    "path": "analysis.change_score",
                    "token": "{{analysis.change_score}}",
                    "category": "Analysis",
                    "label": "Analysis → Change Score",
                    "short_label": "Change Score",
                    "type": "number",
                    "description": "Change score calculated by the monitoring analyst",
                },
                {
                    "path": "analysis.has_change",
                    "token": "{{analysis.has_change}}",
                    "category": "Analysis",
                    "label": "Analysis → Has Change",
                    "short_label": "Has Change",
                    "type": "boolean",
                    "description": "Whether a change was confirmed",
                },
            ]
        )

    variables.extend(
        [
            {
                "path": "workflow.started_at",
                "token": "{{workflow.started_at}}",
                "category": "Workflow",
                "label": "Workflow → Timestamp",
                "short_label": "Timestamp",
                "type": "string",
                "description": "ISO timestamp when this workflow run started",
            },
            {
                "path": "run_id",
                "token": "{{run_id}}",
                "category": "Workflow",
                "label": "Workflow → Run ID",
                "short_label": "Run ID",
                "type": "string",
                "description": "Unique identifier for this workflow run",
            },
            {
                "path": "trigger_type",
                "token": "{{trigger_type}}",
                "category": "Workflow",
                "label": "Workflow → Trigger Type",
                "short_label": "Trigger Type",
                "type": "string",
                "description": "How this run was triggered (site_change, schedule, manual)",
            },
            {
                "path": "workflow.id",
                "token": "{{workflow.id}}",
                "category": "Workflow",
                "label": "Workflow → Workflow ID",
                "short_label": "Workflow ID",
                "type": "integer",
                "description": "Workflow definition ID",
            },
        ]
    )

    if definition is not None:
        node_map = {n.id: n for n in definition.nodes}
        if target_node_id and target_node_id in node_map:
            producer_ids = _upstream_node_ids(definition, target_node_id)
        else:
            producer_ids = [n.id for n in definition.nodes if n.id != target_node_id]

        for nid in producer_ids:
            node = node_map[nid]
            node_vars, node_sample = _node_output_variables(node)
            if node_sample:
                sample_context["nodes"][nid] = node_sample
            variables.extend(node_vars)

    return {
        "trigger_type": trigger_type,
        "target_node_id": target_node_id,
        "categories": ["Site", "Change", "Analysis", "Workflow", "Previous Node Outputs"],
        "aliases": dict(CONTEXT_PATH_ALIASES),
        "variables": variables,
        "sample_context": sample_context,
    }


def validate_template_strings(
    values: list[str],
    catalog: dict[str, Any],
) -> list[dict[str, str]]:
    """Validate template expressions against a variable catalog without silent empty fallbacks."""
    valid_paths = {v["path"] for v in catalog.get("variables", [])}
    aliases = catalog.get("aliases") or {}
    errors: list[dict[str, str]] = []

    for text in values:
        if not isinstance(text, str):
            continue
        if UNCLOSED_OPEN_RE.search(text):
            errors.append(
                {
                    "expression": text,
                    "message": "Unclosed '{{' expression; wrap variables as {{path}}.",
                }
            )
            continue

        for match in ANY_MUSTACHE_RE.finditer(text):
            raw = match.group(0)
            inner = raw[2:-2].strip()
            if not inner or not re.fullmatch(r"[a-zA-Z0-9_.]+", inner):
                errors.append(
                    {
                        "expression": raw,
                        "message": f"Invalid variable syntax {raw}; expected {{path.to.field}}.",
                    }
                )
                continue
            resolved_path = aliases.get(inner, inner)
            if resolved_path not in valid_paths:
                errors.append(
                    {
                        "expression": raw,
                        "path": inner,
                        "message": (
                            f"Unknown or unavailable variable {raw}. "
                            "Verify the field exists in trigger context or an upstream connected node."
                        ),
                    }
                )

    return errors


__all__ = [
    "CONTEXT_PATH_ALIASES",
    "TEMPLATE_VAR_RE",
    "build_variable_catalog",
    "validate_template_strings",
]
