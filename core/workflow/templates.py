"""Built-in reusable workflow templates."""

from copy import deepcopy
from typing import Any, Optional

from core.workflow.schema import WorkflowDefinition
from core.workflow.validator import validate_workflow

WEBSITE_CHANGE_INTELLIGENCE_TEMPLATE_ID = "website_change_intelligence_pipeline"
COMPETITOR_PRICE_INTELLIGENCE_TEMPLATE_ID = "competitor_price_intelligence"


def _ai_analyst_output_schema() -> dict[str, Any]:
    return {
        "schema_name": "website_change_analysis",
        "type": "object",
        "required": [
            "summary",
            "category",
            "severity",
            "business_impact",
            "recommended_action",
        ],
        "properties": {
            "summary": {
                "type": "string",
                "title": "Summary",
                "minLength": 1,
            },
            "category": {
                "type": "string",
                "title": "Category",
                "enum": [
                    "pricing",
                    "product",
                    "availability",
                    "content",
                    "policy",
                    "layout",
                    "technical",
                    "other",
                ],
            },
            "severity": {
                "type": "string",
                "title": "Severity",
                "enum": ["low", "medium", "high", "critical"],
            },
            "business_impact": {
                "type": "string",
                "title": "Business Impact",
                "minLength": 1,
            },
            "recommended_action": {
                "type": "string",
                "title": "Recommended Action",
                "minLength": 1,
            },
        },
    }


def _google_sheets_target(
    *,
    integration_id: Optional[int] = None,
    spreadsheet_id: str = "",
    spreadsheet_name: str = "",
    worksheet_name: str = "",
) -> dict[str, Any]:
    target: dict[str, Any] = {
        "operation": "append_rows",
        "spreadsheet_id": spreadsheet_id,
        "spreadsheet_name": spreadsheet_name,
        "worksheet_name": worksheet_name,
    }
    if integration_id is not None:
        target["integration_id"] = integration_id
    return target


def build_competitor_price_intelligence_definition(
    *,
    site_id: Optional[int] = None,
    sheets_integration_id: Optional[int] = None,
    spreadsheet_id: str = "",
    spreadsheet_name: str = "",
    worksheet_name: str = "",
    gmail_integration_id: Optional[int] = None,
    recipient_email: str = "",
) -> dict[str, Any]:
    """Build the Competitor Price Intelligence workflow (Slack intentionally excluded)."""
    sheets_target = _google_sheets_target(
        integration_id=sheets_integration_id,
        spreadsheet_id=spreadsheet_id,
        spreadsheet_name=spreadsheet_name,
        worksheet_name=worksheet_name,
    )
    gmail_payload: dict[str, Any] = {
        "to": recipient_email,
        "subject": "[Price Alert: {{nodes.transform_normalize.severity}}] {{nodes.transform_normalize.url}}",
        "body": (
            "Significant competitor change detected on {{nodes.transform_normalize.url}}.\n\n"
            "Summary: {{nodes.transform_normalize.summary}}\n"
            "Category: {{nodes.transform_normalize.category}}\n"
            "Severity: {{nodes.transform_normalize.severity}}\n"
            "Business Impact: {{nodes.transform_normalize.business_impact}}\n"
            "Recommended Action: {{nodes.transform_normalize.recommended_action}}\n"
            "Timestamp: {{nodes.transform_normalize.timestamp}}"
        ),
    }
    if gmail_integration_id is not None:
        gmail_payload["integration_id"] = gmail_integration_id

    definition: dict[str, Any] = {
        "schema_version": "1.0",
        "name": "Competitor Price Intelligence",
        "trigger": {
            "type": "site_change",
            "site_id": site_id,
        },
        "nodes": [
            {
                "id": "ai_analyst",
                "type": "ai_operation",
                "operation": "extract",
                "prompt_template": (
                    "Analyze the competitor website change for {{site.url}} "
                    "(monitoring goal: {{site.instruction}}).\n\n"
                    "Monitoring signals:\n"
                    "- Change type: {{analysis.change_type}}\n"
                    "- Initial severity: {{analysis.severity}}\n"
                    "- Change score: {{analysis.change_score}}\n"
                    "- Diff summary: {{analysis.summary}}\n"
                    "- Detected at: {{detected_at}}\n\n"
                    "Return a JSON object with exact keys:\n"
                    "- summary: concise 1-2 sentence explanation of what changed\n"
                    "- category: one of pricing, product, availability, content, policy, layout, technical, other\n"
                    "- severity: one of low, medium, high, critical\n"
                    "- business_impact: concise summary of competitive/revenue impact\n"
                    "- recommended_action: concrete next step for the pricing or product team"
                ),
                "output_schema": _ai_analyst_output_schema(),
            },
            {
                "id": "transform_normalize",
                "type": "transform",
                "mappings": {
                    "url": "site.url",
                    "summary": "nodes.ai_analyst.summary",
                    "category": "nodes.ai_analyst.category",
                    "severity": "nodes.ai_analyst.severity",
                    "business_impact": "nodes.ai_analyst.business_impact",
                    "recommended_action": "nodes.ai_analyst.recommended_action",
                    "timestamp": "workflow.started_at",
                },
            },
            {
                "id": "price_impact_decision",
                "type": "condition",
                "expression": {
                    "field": "nodes.transform_normalize.severity",
                    "op": "in",
                    "value": ["high", "critical"],
                },
            },
            {
                "id": "gmail_alert",
                "type": "action",
                "handler": "email",
                "payload_template": gmail_payload,
            },
            {
                "id": "sheets_escalation",
                "type": "action",
                "handler": "google_sheets",
                "payload_template": {
                    **deepcopy(sheets_target),
                    "message": "Significant price impact escalation record",
                    "values": [
                        [
                            "[SIGNIFICANT PRICE ALERT]",
                            "{{nodes.transform_normalize.url}}",
                            "{{nodes.transform_normalize.summary}}",
                            "{{nodes.transform_normalize.category}}",
                            "{{nodes.transform_normalize.severity}}",
                            "{{nodes.transform_normalize.business_impact}}",
                            "{{nodes.transform_normalize.recommended_action}}",
                            "{{nodes.transform_normalize.timestamp}}",
                        ]
                    ],
                },
            },
            {
                "id": "sheets_normal",
                "type": "action",
                "handler": "google_sheets",
                "payload_template": {
                    **deepcopy(sheets_target),
                    "message": "Routine competitor intelligence log",
                    "values": [
                        [
                            "{{nodes.transform_normalize.url}}",
                            "{{nodes.transform_normalize.summary}}",
                            "{{nodes.transform_normalize.category}}",
                            "{{nodes.transform_normalize.severity}}",
                            "{{nodes.transform_normalize.business_impact}}",
                            "{{nodes.transform_normalize.recommended_action}}",
                            "{{nodes.transform_normalize.timestamp}}",
                        ]
                    ],
                },
            },
            {
                "id": "final_audit_log",
                "type": "transform",
                "mappings": {
                    "url": "nodes.transform_normalize.url",
                    "severity": "nodes.transform_normalize.severity",
                    "category": "nodes.transform_normalize.category",
                    "summary": "nodes.transform_normalize.summary",
                    "completed_at": "workflow.started_at",
                },
            },
        ],
        "edges": [
            {"from": "ai_analyst", "to": "transform_normalize"},
            {"from": "transform_normalize", "to": "price_impact_decision"},
            {
                "from": "price_impact_decision",
                "to": "gmail_alert",
                "branch": "true",
            },
            {"from": "gmail_alert", "to": "sheets_escalation"},
            {"from": "sheets_escalation", "to": "final_audit_log"},
            {
                "from": "price_impact_decision",
                "to": "sheets_normal",
                "branch": "false",
            },
            {"from": "sheets_normal", "to": "final_audit_log"},
        ],
    }

    parsed = WorkflowDefinition.model_validate(definition)
    validate_workflow(parsed)
    return definition


def build_website_change_intelligence_definition(
    *,
    site_id: Optional[int] = None,
    integration_id: Optional[int] = None,
    spreadsheet_id: str = "",
    spreadsheet_name: str = "",
    worksheet_name: str = "",
) -> dict[str, Any]:
    """Build the multi-node Website Change Intelligence Pipeline workflow definition."""
    sheets_target = _google_sheets_target(
        integration_id=integration_id,
        spreadsheet_id=spreadsheet_id,
        spreadsheet_name=spreadsheet_name,
        worksheet_name=worksheet_name,
    )

    definition: dict[str, Any] = {
        "schema_version": "1.0",
        "name": "Website Change Intelligence Pipeline",
        "trigger": {
            "type": "site_change",
            "site_id": site_id,
        },
        "nodes": [
            {
                "id": "ai_analysis",
                "type": "ai_operation",
                "operation": "extract",
                "prompt_template": (
                    "Analyze the detected website change for {{site.url}} "
                    "(monitoring goal: {{site.instruction}}).\n\n"
                    "Monitoring signals:\n"
                    "- Change type: {{analysis.change_type}}\n"
                    "- Initial severity: {{analysis.severity}}\n"
                    "- Change score: {{analysis.change_score}}\n"
                    "- Diff summary: {{analysis.summary}}\n"
                    "- Detected at: {{detected_at}}\n\n"
                    "Return a JSON object with exact keys:\n"
                    "- summary: concise 1-2 sentence explanation of what changed\n"
                    "- category: one of pricing, product, availability, content, policy, layout, technical, other\n"
                    "- severity: one of low, medium, high, critical\n"
                    "- business_impact: concise summary of business or customer impact\n"
                    "- recommended_action: concrete next step for the team"
                ),
                "output_schema": _ai_analyst_output_schema(),
            },
            {
                "id": "severity_router",
                "type": "condition",
                "expression": {
                    "field": "nodes.ai_analysis.severity",
                    "op": "in",
                    "value": ["high", "critical"],
                },
            },
            {
                "id": "escalate_significant_change",
                "type": "action",
                "handler": "google_sheets",
                "payload_template": {
                    **deepcopy(sheets_target),
                    "message": "Significant change escalation row",
                    "values": [
                        [
                            "[SIGNIFICANT ALERT]",
                            "{{site.url}}",
                            "{{nodes.ai_analysis.severity}}",
                            "{{nodes.ai_analysis.summary}}",
                            "{{nodes.ai_analysis.business_impact}}",
                            "{{nodes.ai_analysis.recommended_action}}",
                            "{{workflow.started_at}}",
                        ]
                    ],
                },
            },
            {
                "id": "minor_change_note",
                "type": "transform",
                "mappings": {
                    "severity": "nodes.ai_analysis.severity",
                    "category": "nodes.ai_analysis.category",
                    "summary": "nodes.ai_analysis.summary",
                },
            },
            {
                "id": "log_to_sheets",
                "type": "action",
                "handler": "google_sheets",
                "payload_template": {
                    **deepcopy(sheets_target),
                    "message": "Structured change intelligence log",
                    "values": [
                        [
                            "{{site.url}}",
                            "{{nodes.ai_analysis.summary}}",
                            "{{nodes.ai_analysis.category}}",
                            "{{nodes.ai_analysis.severity}}",
                            "{{nodes.ai_analysis.business_impact}}",
                            "{{nodes.ai_analysis.recommended_action}}",
                            "{{workflow.started_at}}",
                        ]
                    ],
                },
            },
        ],
        "edges": [
            {"from": "ai_analysis", "to": "severity_router"},
            {
                "from": "severity_router",
                "to": "escalate_significant_change",
                "branch": "true",
            },
            {
                "from": "severity_router",
                "to": "minor_change_note",
                "branch": "false",
            },
            {"from": "escalate_significant_change", "to": "log_to_sheets"},
            {"from": "minor_change_note", "to": "log_to_sheets"},
        ],
    }

    parsed = WorkflowDefinition.model_validate(definition)
    validate_workflow(parsed)
    return definition


def list_workflow_templates() -> list[dict[str, Any]]:
    """Return built-in workflow templates available to the Workflow Builder UI."""
    return [
        {
            "id": WEBSITE_CHANGE_INTELLIGENCE_TEMPLATE_ID,
            "name": "Website Change Intelligence Pipeline",
            "description": (
                "Analyze website changes with structured AI extraction, route significant "
                "(high/critical) vs minor updates cleanly, and log intelligence rows to Google Sheets."
            ),
            "requires_google_sheets": True,
            "definition": build_website_change_intelligence_definition(),
        },
        {
            "id": COMPETITOR_PRICE_INTELLIGENCE_TEMPLATE_ID,
            "name": "Competitor Price Intelligence",
            "description": (
                "AI Change Analyst + Transform & Normalize + Price Impact Decision routing "
                "significant changes to Gmail + Google Sheets escalation and routine changes to Google Sheets."
            ),
            "requires_google_sheets": True,
            "definition": build_competitor_price_intelligence_definition(),
        },
    ]


__all__ = [
    "COMPETITOR_PRICE_INTELLIGENCE_TEMPLATE_ID",
    "WEBSITE_CHANGE_INTELLIGENCE_TEMPLATE_ID",
    "build_competitor_price_intelligence_definition",
    "build_website_change_intelligence_definition",
    "list_workflow_templates",
]
