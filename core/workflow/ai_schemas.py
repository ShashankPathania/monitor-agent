"""Structured Pydantic validation schemas for AIOperationNode outputs."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model, field_validator


ChangeCategory = Literal[
    "pricing",
    "product",
    "availability",
    "content",
    "policy",
    "layout",
    "technical",
    "other",
]
ChangeSeverity = Literal["low", "medium", "high", "critical"]


class WebsiteChangeAnalysisOutput(BaseModel):
    """Structured output contract for Website Change Intelligence Pipeline AI nodes."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=2000)
    category: ChangeCategory
    severity: ChangeSeverity
    business_impact: str = Field(min_length=1, max_length=2000)
    recommended_action: str = Field(min_length=1, max_length=2000)

    @field_validator("summary", "business_impact", "recommended_action", mode="before")
    @classmethod
    def _strip_non_empty(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("category", "severity", mode="before")
    @classmethod
    def _normalize_enum(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value


NAMED_AI_OUTPUT_MODELS: dict[str, type[BaseModel]] = {
    "website_change_analysis": WebsiteChangeAnalysisOutput,
}

_JSON_TYPE_MAP: dict[str, Any] = {
    "string": str,
    "number": float,
    "integer": int,
    "boolean": bool,
    "array": list[Any],
    "object": dict[str, Any],
}


def validate_ai_output(
    parsed: dict[str, Any],
    output_schema: dict[str, Any],
) -> dict[str, Any]:
    """Validate parsed AI JSON output against a named or JSON-Schema-like Pydantic model."""
    schema_name = output_schema.get("schema_name")
    if isinstance(schema_name, str) and schema_name in NAMED_AI_OUTPUT_MODELS:
        model_cls = NAMED_AI_OUTPUT_MODELS[schema_name]
        return model_cls.model_validate(parsed).model_dump()

    properties = output_schema.get("properties")
    required = output_schema.get("required") or []

    if isinstance(properties, dict) and properties:
        fields: dict[str, Any] = {}
        required_set = set(required) if isinstance(required, list) else set()
        for field_name, prop_cfg in properties.items():
            if not isinstance(prop_cfg, dict):
                continue
            enum_vals = prop_cfg.get("enum")
            if isinstance(enum_vals, list) and enum_vals:
                py_type: Any = Literal[tuple(enum_vals)]  # type: ignore[valid-type]
            else:
                py_type = _JSON_TYPE_MAP.get(str(prop_cfg.get("type", "")).lower(), Any)

            field_kwargs: dict[str, Any] = {}
            if py_type is str and isinstance(prop_cfg.get("minLength"), int):
                field_kwargs["min_length"] = prop_cfg["minLength"]

            if field_name in required_set:
                fields[field_name] = (py_type, Field(**field_kwargs) if field_kwargs else ...)
            else:
                fields[field_name] = (
                    py_type | None,
                    Field(default=None, **field_kwargs),
                )

        dynamic_model = create_model(
            "DynamicAIOperationOutput",
            __config__=ConfigDict(extra="allow"),
            **fields,
        )
        return dynamic_model.model_validate(parsed).model_dump()

    if isinstance(required, list) and required:
        missing = [k for k in required if k not in parsed]
        if missing:
            raise ValueError(f"AI operation output missing required fields: {missing}")

    return parsed


__all__ = [
    "ChangeCategory",
    "ChangeSeverity",
    "NAMED_AI_OUTPUT_MODELS",
    "ValidationError",
    "WebsiteChangeAnalysisOutput",
    "validate_ai_output",
]
