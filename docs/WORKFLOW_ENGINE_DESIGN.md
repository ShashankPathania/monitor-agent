# Monitor Agent — Workflow Engine Design

> **Status:** Design Proposal (No code changes implemented)  
> **Target:** Evolve `core/workflow/` from a basic `eval()` rule matcher into a typed, durable, versioned workflow automation engine integrated with `MonitoringOrchestrator`, `ActionExecution`, and `ApprovalService`.

---

## 1. Current Architecture Assessment

### 1.1 What exists today
- **`core/workflow/engine.py` (`WorkflowEngine`):** A 30-line class that accepts `rules: dict` and evaluates `condition` strings against `{change_type, severity, change_score, has_change}` using `eval(condition, {"__builtins__": {}}, context)`.
- **`core/orchestrator.py` (`MonitoringOrchestrator._evaluate_workflow_rules`):** Calls `WorkflowEngine(site.workflow_rules).evaluate(analysis, change_score)` and logs `"rules_triggered"` to `AuditLog`, **but does not use the result to drive action selection** (`GAP-006`).
- **`core/actions/`:** Durable `ActionExecution` and `ActionAttempt` lifecycle (`executions.py`), bounded retries with jittered exponential backoff (`retry_policy.py`, `retry_worker.py` running every 15s in `api/main.py` lifespan), and 6 deterministic handlers (`email`, `slack`, `notion`, `github`, `n8n`, `webhook`).
- **`core/approvals/`:** `ApprovalService` (`service.py`) with lazy TTL expiry, atomic `pending -> resolving` claim, signed immutable `proposal_snapshot.py`, and `ApprovalNotifier` (`notifier.py`).
- **`core/security/`:** Centralized SSRF protection (`outbound.py`) and per-site HMAC-derived token encryption (`site_encryption.py`).
- **`db/models.py`:** `MonitorSite.workflow_rules` (JSON), `MonitoringRun`, `MonitoringRunLease`, `ActionExecution`, `ActionAttempt`, `ApprovalRequest`.

### 1.2 Reusable Components
- `ActionHandlerRegistry` & all 6 handlers (`core/actions/handlers/*`)
- `ActionExecutionService` & `retry_worker.py` (durable delivery, idempotency, retries)
- `ApprovalService` & `proposal_snapshot.py` (human-in-the-loop gating & immutable payloads)
- `LLMRouter` (`core/llm/router.py`) & `extract_entities` (`core/entities/extractor.py`) for AI nodes
- `resolve_token` (`core/security/site_encryption.py`) & `outbound.py` for secret resolution and SSRF safety

### 1.3 Identified Limitations & Technical Debt
1. **Unrestricted `eval()`:** `WorkflowEngine._eval()` uses Python `eval()`, which is unsafe for untrusted/LLM-generated conditions and cannot be statically validated.
2. **Disconnected from execution:** `MonitoringOrchestrator` logs triggered rules but still delegates all enabled site actions to `ActionAgent.run()` regardless of rule outcomes.
3. **No multi-step state or branching:** There is no concept of workflow nodes, edges, intermediate node outputs, wait states, or resume-from-node after approval/restart.
4. **No workflow versioning:** `MonitorSite.workflow_rules` is an unversioned JSON column.

---

## 2. Proposed Architecture

A **modular monolith** fitting directly into the existing FastAPI + SQLAlchemy + APScheduler stack (no Kafka, Temporal, Redis, or microservices):

1. **Typed Workflow Graph (`core/workflow/schema.py`):** Pydantic v2 models defining `WorkflowDefinition`, `WorkflowNode` (discriminated union by `type`), `WorkflowEdge`, and a safe AST/operator-based `ConditionExpression` (no `eval()`).
2. **Graph Validator (`core/workflow/validator.py`):** Validates DAG acyclicity, unique node IDs, valid edge targets, reachable nodes from trigger, and handler/secret references before saving or publishing.
3. **Safe Expression Evaluator (`core/workflow/expressions.py`):** Evaluates structured condition trees (`all`, `any`, `not`, `eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `contains`, `in`) against a read-only execution context.
4. **Durable Workflow Runner (`core/workflow/runner.py`):** Executes a `WorkflowRun` node-by-node, persisting `WorkflowNodeRun` checkpoints after each step, pausing on `wait` or `approval` nodes, and resuming cleanly after restarts.
5. **Bridge to Existing Infrastructure:**
   - `action` nodes create/execute `ActionExecution` + `ActionAttempt` via `ActionExecutionService`.
   - `approval` nodes create `ApprovalRequest` via `ApprovalService.create_pending()` with a signed `proposal_snapshot` and pause the `WorkflowRun` (`waiting_approval`). When `ApprovalService.approve()` completes, it resumes the `WorkflowRun`.

**Why this fits:** It reuses 100% of the existing durable action, retry, approval, and security infrastructure while keeping execution state in SQLite/PostgreSQL.

---

## 3. Workflow Definition Schema & Example

```json
{
  "schema_version": "1.0",
  "name": "Competitor Price Increase Alert",
  "trigger": {
    "type": "site_change",
    "site_id": 1
  },
  "nodes": [
    {
      "id": "check_price",
      "type": "condition",
      "expression": {
        "all": [
          {"field": "analysis.change_type", "op": "eq", "value": "price_rise"},
          {"field": "analysis.change_score", "op": "gt", "value": 10.0}
        ]
      }
    },
    {
      "id": "approve_slack",
      "type": "approval",
      "policy": "high_risk",
      "action_node_id": "notify_slack"
    },
    {
      "id": "notify_slack",
      "type": "action",
      "handler": "slack",
      "payload_template": {
        "message": "Price increased by {{analysis.change_score}}% on {{site.url}}"
      }
    }
  ],
  "edges": [
    {"from": "check_price", "to": "approve_slack", "branch": "true"},
    {"from": "approve_slack", "to": "notify_slack", "branch": "approved"}
  ]
}
```

---

## 4. Node Types & Responsibilities

| Node Type | Responsibility | Determinism / Security |
|---|---|---|
| `trigger` | Entry point (`site_change`, `schedule`, `manual`) | Validates tenant ownership |
| `condition` | Evaluates structured `ConditionExpression` | Pure deterministic; no `eval()` |
| `transform` | Maps/extracts fields using safe path templates | No arbitrary code execution |
| `ai_operation` | Classification, summarization, or structured extraction via `LLMRouter` | Bounded input chars; output validated against schema |
| `action` | Dispatches to `ActionHandlerRegistry` via `ActionExecutionService` | Uses `resolve_token()` at execution time; no plaintext secrets in definition |
| `approval` | Creates `ApprovalRequest` with signed `proposal_snapshot` and pauses run | Resumes only on `approved` |
| `wait` | Pauses `WorkflowRun` until `resume_at` timestamp | Resumed by existing 15s APScheduler worker |

---

## 5. Execution Lifecycle & Database Changes

### 5.1 New Tables (`db/models.py`)
- **`workflow_definitions`:** `id`, `user_id` (FK `users.id`), `site_id` (nullable FK `monitor_sites.id`), `name`, `is_active`.
- **`workflow_versions`:** `id`, `workflow_id` (FK), `version` (int), `definition_json` (JSON), `created_at`.
- **`workflow_runs`:** `id` (UUID), `workflow_version_id` (FK), `monitoring_run_id` (nullable FK), `user_id` (FK), `status` (`pending`, `running`, `waiting_approval`, `waiting_timer`, `completed`, `failed`), `context_json` (JSON), `current_node_id`, `resume_at`, `created_at`, `updated_at`.
- **`workflow_node_runs`:** `id`, `workflow_run_id` (FK, `ON DELETE CASCADE`), `node_id`, `status` (`pending`, `running`, `completed`, `failed`, `skipped`), `input_json`, `output_json`, `error_message`, `action_execution_id` (nullable FK), `approval_request_id` (nullable FK), `started_at`, `completed_at`.

### 5.2 Execution, Retry, Approval & Resume Behavior
- **Checkpoints:** Each `WorkflowNodeRun` is committed before moving to the next node. On restart, `WorkflowRunner` resumes from the first non-completed node using persisted `context_json`.
- **Retries:** `action` nodes delegate to `ActionExecutionService` and `retry_worker.py` (5 attempts, exponential backoff, `outcome_unknown` for non-idempotent uncertainty).
- **Approvals:** `approval` nodes bind to an immutable `proposal_snapshot` and set `WorkflowRun.status = "waiting_approval"`. `ApprovalService.approve()` triggers `WorkflowRunner.resume(workflow_run_id)`.
- **Tenant Isolation:** All workflow queries and executions scope by `user_id` (`MonitorSite.user_id`), matching REST and MCP authorization.

---

## 6. API Changes

- `POST /api/workflows` — Create workflow + initial validated version.
- `GET /api/workflows` / `GET /api/workflows/{id}` — List/get user's workflows.
- `POST /api/workflows/{id}/versions` — Publish a new immutable version.
- `POST /api/workflows/{id}/run` — Manually trigger a `WorkflowRun`.
- `GET /api/workflow-runs/{run_id}` — Inspect run status and per-node `WorkflowNodeRun` trace (for debugging).

---

## 7. Testing Strategy

1. **Unit tests per node:** Test `condition`, `transform`, `ai_operation` (mocked `LLMRouter`), `action` (stub handler), `approval`, and `wait` independently.
2. **Validator tests:** Reject cycles, unknown node types, missing targets, and `eval()`-style strings.
3. **Resilience tests:** Simulate crash after node 2 and verify resume from node 3 without re-executing node 1–2; verify approval pause/resume and tenant isolation (403/404).

---

## 8. Incremental Implementation Plan

1. **Task 1:** Typed workflow schema (`core/workflow/schema.py`), safe expression evaluator (`expressions.py`), and DAG validator (`validator.py`) + unit tests.
2. **Task 2:** Database models (`WorkflowDefinition`, `WorkflowVersion`, `WorkflowRun`, `WorkflowNodeRun`) + additive migration in `db/migrations.py`.
3. **Task 3:** Core `WorkflowRunner` for `condition`, `transform`, and `action` nodes (bridged to `ActionExecutionService`) + unit tests.
4. **Task 4:** `approval` and `wait` node support + `ApprovalService` resume hook + `retry_worker.py` timer wake-up.
5. **Task 5:** `ai_operation` node (using `LLMRouter`) + `MonitoringOrchestrator` integration.
6. **Task 6:** REST API router (`api/routers/workflows.py`) + API & tenant-isolation tests.
