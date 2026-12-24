"""Graph validator for typed WorkflowDefinition DAGs."""

from collections import defaultdict, deque

from core.workflow.expressions import ExpressionValidationError, validate_expression
from core.workflow.schema import ApprovalNode, ConditionNode, WorkflowDefinition


class WorkflowValidationError(ValueError):
    """Raised when a workflow graph violates structural or semantic rules."""


def validate_workflow(definition: WorkflowDefinition) -> None:
    """Validate node uniqueness, edge references, acyclicity, reachability, and node configs."""
    node_map = {}
    for node in definition.nodes:
        if node.id in node_map:
            raise WorkflowValidationError(f"Duplicate node id: {node.id!r}")
        node_map[node.id] = node

    # Validate node-specific configurations
    for node in definition.nodes:
        if isinstance(node, ConditionNode):
            try:
                validate_expression(node.expression)
            except ExpressionValidationError as exc:
                raise WorkflowValidationError(
                    f"Invalid expression in node {node.id!r}: {exc}"
                ) from exc
        elif isinstance(node, ApprovalNode):
            target = node_map.get(node.action_node_id)
            if target is None or target.type != "action":
                raise WorkflowValidationError(
                    f"Approval node {node.id!r} references invalid action_node_id {node.action_node_id!r}"
                )

    # Validate edges and build adjacency + in-degree
    adj: dict[str, list[str]] = defaultdict(list)
    in_degree: dict[str, int] = {node_id: 0 for node_id in node_map}

    for edge in definition.edges:
        if edge.source not in node_map:
            raise WorkflowValidationError(
                f"Edge references unknown source node {edge.source!r}"
            )
        if edge.target not in node_map:
            raise WorkflowValidationError(
                f"Edge references unknown target node {edge.target!r}"
            )
        if edge.source == edge.target:
            raise WorkflowValidationError(
                f"Self-loop detected on node {edge.source!r}"
            )
        adj[edge.source].append(edge.target)
        in_degree[edge.target] += 1

    # Detect cycles via Kahn's algorithm
    entry_nodes = [nid for nid, deg in in_degree.items() if deg == 0]
    if not entry_nodes:
        raise WorkflowValidationError(
            "Workflow graph has no entry node (cycle detected)"
        )

    queue = deque(entry_nodes)
    visited_count = 0
    while queue:
        current = queue.popleft()
        visited_count += 1
        for nxt in adj[current]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    if visited_count != len(node_map):
        raise WorkflowValidationError("Workflow graph contains a cycle")
