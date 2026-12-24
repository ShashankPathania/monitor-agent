"""Safe, deterministic condition expression validator and evaluator (no eval/exec)."""

from typing import Any

SUPPORTED_LEAF_OPS = frozenset({"eq", "neq", "gt", "gte", "lt", "lte", "contains", "in"})
LOGICAL_OPS = frozenset({"all", "any", "not"})


class ExpressionValidationError(ValueError):
    """Raised when a condition expression has an invalid structure or operator."""


def validate_expression(expr: Any) -> None:
    """Validate a condition expression tree without executing it."""
    if not isinstance(expr, dict) or not expr:
        raise ExpressionValidationError("Expression must be a non-empty dict")

    keys = set(expr.keys())
    logical_keys = keys & LOGICAL_OPS
    if logical_keys:
        if len(keys) != 1:
            raise ExpressionValidationError(
                f"Logical expression must contain only one key, got {sorted(keys)}"
            )
        op = next(iter(logical_keys))
        operand = expr[op]
        if op in ("all", "any"):
            if not isinstance(operand, list) or not operand:
                raise ExpressionValidationError(f"'{op}' must be a non-empty list")
            for item in operand:
                validate_expression(item)
        else:  # not
            validate_expression(operand)
        return

    if "field" not in expr or "op" not in expr or "value" not in expr:
        raise ExpressionValidationError(
            "Leaf expression must contain 'field', 'op', and 'value'"
        )
    if not isinstance(expr["field"], str) or not expr["field"].strip():
        raise ExpressionValidationError("Expression 'field' must be a non-empty string")
    op = expr["op"]
    if not isinstance(op, str) or op not in SUPPORTED_LEAF_OPS:
        raise ExpressionValidationError(f"Unsupported operator: {op!r}")


def _resolve_field(context: dict[str, Any], field_path: str) -> tuple[bool, Any]:
    """Resolve a dot-separated field path from context. Returns (found, value)."""
    current: Any = context
    for part in field_path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return False, None
    return True, current


def _compare(op: str, left: Any, right: Any) -> bool:
    if op == "eq":
        return left == right
    if op == "neq":
        return left != right
    if op in ("gt", "gte", "lt", "lte"):
        if isinstance(left, bool) or isinstance(right, bool):
            return False
        if not isinstance(left, (int, float)) or not isinstance(right, (int, float)):
            if type(left) is not type(right):
                return False
        try:
            if op == "gt":
                return bool(left > right)
            if op == "gte":
                return bool(left >= right)
            if op == "lt":
                return bool(left < right)
            return bool(left <= right)
        except TypeError:
            return False
    if op == "contains":
        if isinstance(left, str) and isinstance(right, str):
            return right in left
        if isinstance(left, (list, tuple, set, dict)):
            return right in left
        return False
    if op == "in":
        if isinstance(right, (list, tuple, set, str, dict)):
            try:
                return left in right
            except TypeError:
                return False
        return False
    return False


def evaluate_expression(expr: dict[str, Any], context: dict[str, Any]) -> bool:
    """Validate and deterministically evaluate a condition expression against context."""
    validate_expression(expr)

    if "all" in expr:
        return all(evaluate_expression(sub, context) for sub in expr["all"])
    if "any" in expr:
        return any(evaluate_expression(sub, context) for sub in expr["any"])
    if "not" in expr:
        return not evaluate_expression(expr["not"], context)

    found, left = _resolve_field(context, expr["field"])
    if not found:
        return False
    return _compare(expr["op"], left, expr["value"])
