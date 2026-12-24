"""Typed, versioned Pydantic v2 schemas for Monitor Agent workflows."""

from typing import Annotated, Any, Literal, Optional, Union
from pydantic import BaseModel, ConfigDict, Field


class TriggerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["site_change", "schedule", "manual"]
    site_id: Optional[int] = Field(default=None, gt=0)
    schedule_cron: Optional[str] = None


class ConditionNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    type: Literal["condition"]
    expression: dict[str, Any]


class TransformNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    type: Literal["transform"]
    mappings: dict[str, str] = Field(min_length=1)


class AIOperationNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    type: Literal["ai_operation"]
    operation: Literal["classify", "summarize", "extract"]
    prompt_template: str = Field(min_length=1)
    output_schema: Optional[dict[str, Any]] = None


class ActionNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    type: Literal["action"]
    handler: Literal["email", "slack", "notion", "github", "n8n", "webhook", "google_sheets"]
    payload_template: dict[str, Any] = Field(default_factory=dict)


class ApprovalNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    type: Literal["approval"]
    policy: Literal["always", "high_risk", "never"] = "high_risk"
    action_node_id: str = Field(min_length=1)


class WaitNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    type: Literal["wait"]
    delay_seconds: int = Field(gt=0, le=86400 * 30)


WorkflowNode = Annotated[
    Union[
        ConditionNode,
        TransformNode,
        AIOperationNode,
        ActionNode,
        ApprovalNode,
        WaitNode,
    ],
    Field(discriminator="type"),
]


class WorkflowEdge(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    source: str = Field(alias="from", min_length=1)
    target: str = Field(alias="to", min_length=1)
    branch: Optional[str] = None


class WorkflowDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    name: str = Field(min_length=1)
    trigger: TriggerConfig
    nodes: list[WorkflowNode] = Field(min_length=1)
    edges: list[WorkflowEdge] = Field(default_factory=list)
