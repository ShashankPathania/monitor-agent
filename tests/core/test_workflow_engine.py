from core.workflow.engine import WorkflowEngine
from core.agents.events import AnalysisEvent


def test_workflow_evaluates_price_drop_rule():
    engine = WorkflowEngine({
        "rules": [
            {
                "id": "price_drop_20",
                "condition": "change_type == 'price_drop' and change_score > 1.0",
                "actions": [{"type": "email", "priority": "high"}],
            }
        ]
    })
    analysis = AnalysisEvent(
        run_id="r1",
        site_id=1,
        has_change=True,
        change_type="price_drop",
        severity="high",
    )
    triggered = engine.evaluate(analysis, change_score=5.0)
    assert len(triggered) == 1
    assert triggered[0]["id"] == "price_drop_20"


import pytest
from pydantic import ValidationError

from core.workflow.expressions import ExpressionValidationError, evaluate_expression
from core.workflow.schema import WorkflowDefinition
from core.workflow.validator import WorkflowValidationError, validate_workflow


def _sample_workflow_dict():
    return {
        "schema_version": "1.0",
        "name": "Competitor Price Increase Alert",
        "trigger": {"type": "site_change", "site_id": 1},
        "nodes": [
            {
                "id": "check_price",
                "type": "condition",
                "expression": {
                    "all": [
                        {"field": "analysis.change_type", "op": "eq", "value": "price_rise"},
                        {"field": "analysis.change_score", "op": "gt", "value": 10.0},
                    ]
                },
            },
            {
                "id": "approve_slack",
                "type": "approval",
                "policy": "high_risk",
                "action_node_id": "notify_slack",
            },
            {
                "id": "notify_slack",
                "type": "action",
                "handler": "slack",
                "payload_template": {"message": "Price increased"},
            },
        ],
        "edges": [
            {"from": "check_price", "to": "approve_slack", "branch": "true"},
            {"from": "approve_slack", "to": "notify_slack", "branch": "approved"},
        ],
    }


def test_valid_workflow_definition_and_branching():
    wf = WorkflowDefinition.model_validate(_sample_workflow_dict())
    validate_workflow(wf)
    assert wf.schema_version == "1.0"
    assert len(wf.nodes) == 3
    assert len(wf.edges) == 2


def test_invalid_workflow_schema_rejected():
    bad = _sample_workflow_dict()
    bad["nodes"][0]["type"] = "python_exec"
    with pytest.raises(ValidationError):
        WorkflowDefinition.model_validate(bad)


def test_duplicate_node_ids_rejected():
    data = _sample_workflow_dict()
    data["nodes"].append(
        {"id": "notify_slack", "type": "wait", "delay_seconds": 60}
    )
    wf = WorkflowDefinition.model_validate(data)
    with pytest.raises(WorkflowValidationError, match="Duplicate node id"):
        validate_workflow(wf)


def test_missing_edge_reference_rejected():
    data = _sample_workflow_dict()
    data["edges"].append({"from": "notify_slack", "to": "nonexistent"})
    wf = WorkflowDefinition.model_validate(data)
    with pytest.raises(WorkflowValidationError, match="unknown target node"):
        validate_workflow(wf)


def test_cyclic_graph_rejected():
    data = _sample_workflow_dict()
    data["edges"].append({"from": "notify_slack", "to": "check_price"})
    wf = WorkflowDefinition.model_validate(data)
    with pytest.raises(WorkflowValidationError, match="cycle"):
        validate_workflow(wf)


def test_expression_operators_and_edge_cases():
    ctx = {
        "analysis": {
            "change_type": "price_rise",
            "change_score": 15.5,
            "summary": "Pro plan increased",
            "tags": ["pricing", "saas"],
        }
    }
    assert evaluate_expression({"field": "analysis.change_type", "op": "eq", "value": "price_rise"}, ctx) is True
    assert evaluate_expression({"field": "analysis.change_score", "op": "gt", "value": 10}, ctx) is True
    assert evaluate_expression({"field": "analysis.change_score", "op": "lt", "value": 20}, ctx) is True
    assert evaluate_expression({"field": "analysis.summary", "op": "contains", "value": "Pro plan"}, ctx) is True
    assert evaluate_expression({"field": "analysis.change_type", "op": "in", "value": ["price_rise", "stock_out"]}, ctx) is True
    assert evaluate_expression(
        {
            "any": [
                {"field": "analysis.change_type", "op": "eq", "value": "other"},
                {"not": {"field": "analysis.change_score", "op": "lt", "value": 10}},
            ]
        },
        ctx,
    ) is True
    # Missing field and incompatible operand types return False predictably
    assert evaluate_expression({"field": "analysis.missing", "op": "eq", "value": "x"}, ctx) is False
    assert evaluate_expression({"field": "analysis.change_type", "op": "gt", "value": 5}, ctx) is False


def test_invalid_expression_structures_and_operators_rejected():
    with pytest.raises(ExpressionValidationError, match="Unsupported operator"):
        evaluate_expression({"field": "a", "op": "eval", "value": "1"}, {})
    with pytest.raises(ExpressionValidationError):
        evaluate_expression({}, {})
    with pytest.raises(ExpressionValidationError):
        evaluate_expression({"all": []}, {})
