# Monitor Agent — Workflow Engine Reliability & Security Audit

> **Status:** Audit Complete (No code or tests modified)  
> **Scope:** `core/workflow/`, `core/orchestrator.py`, `core/approvals/service.py`, `api/routers/workflows.py`, `db/models.py`, `db/migrations.py`, and workflow tests.

---

## 1. Findings

### WF-AUD-001 (High) — Process crash mid-node leaves `WorkflowRun` permanently stuck in `running`
- **Affected:** [core/workflow/runner.py](file:///e:/NEW DOWNLOADS/website-monitoring-agent/website-monitoring-agent/core/workflow/runner.py) (`WorkflowRunner.run`, `process_due_workflow_waits`)
- **Scenario:** `WorkflowRunner.run()` commits `WorkflowRun.status = "running"` and `WorkflowNodeRun.status = "running"`, then executes external I/O (`ActionNode` or `AIOperationNode`). If the process crashes or is killed before the `except`/`finally` block runs, both rows remain `running` indefinitely. `process_due_workflow_waits()` only queries `status == "waiting"`, so nothing ever reconciles or resumes stale `running` runs.
- **Why insufficient:** Unlike `MonitoringRun` (which has `MonitoringRunLease` + `expires_at`), `WorkflowRun` has no lease/heartbeat or stale-claim reconciliation.
- **Recommended fix:** Add `claim_token` / `claim_expires_at` (or `updated_at` staleness threshold) and a reconciliation pass in `process_due_workflow_waits()` (or a dedicated helper) that marks stale `running` runs/nodes as `failed` (or `outcome_unknown` for in-flight actions).
- **Type:** Code change + tests.

### WF-AUD-002 (High) — No atomic claim on `WorkflowRunner.run()` allows concurrent execution
- **Affected:** [core/workflow/runner.py](file:///e:/NEW DOWNLOADS/website-monitoring-agent/website-monitoring-agent/core/workflow/runner.py) (`WorkflowRunner.run`)
- **Scenario:** `WorkflowRunner.run()` reads `self.workflow_run.status` and sets `status = "running"` without an atomic `UPDATE workflow_runs SET status='running' WHERE id=:id AND status IN ('pending', 'failed')`. Two concurrent callers on the same `WorkflowRun` can both pass and execute the same node simultaneously.
- **Why insufficient:** `process_due_workflow_waits()` uses an atomic `UPDATE ... WHERE status='waiting'`, but `WorkflowRunner.run()` itself does not.
- **Recommended fix:** Perform an atomic claim at the start of `WorkflowRunner.run()` (when not already claimed by `process_due_workflow_waits()`).
- **Type:** Code change + tests.

### WF-AUD-003 (High) — Expired `ApprovalRequest` leaves waiting `WorkflowRun` stuck in `waiting`
- **Affected:** [core/approvals/service.py](file:///e:/NEW DOWNLOADS/website-monitoring-agent/website-monitoring-agent/core/approvals/service.py) (`ApprovalService._expire_stale`)
- **Scenario:** `_expire_stale()` marks pending `ApprovalRequest` rows older than `APPROVAL_TTL_HOURS` as `"expired"`, but does not call `resume_workflow_from_approval(self.db, req.id)`. The associated `WorkflowRun` and `WorkflowNodeRun` remain `"waiting"` forever.
- **Why insufficient:** `resume_workflow_from_approval()` already handles `approval_req.status == "expired"`, but is only invoked from `approve()` and `reject()`.
- **Recommended fix:** Call `resume_workflow_from_approval(self.db, req.id, registry=self.registry)` for each expired request in `_expire_stale()`.
- **Type:** Code change + tests.

### WF-AUD-004 (Medium) — Synchronous workflow execution blocks monitoring & HTTP requests
- **Affected:** [core/orchestrator.py](file:///e:/NEW DOWNLOADS/website-monitoring-agent/website-monitoring-agent/core/orchestrator.py) (`_trigger_workflows`), [api/routers/workflows.py](file:///e:/NEW DOWNLOADS/website-monitoring-agent/website-monitoring-agent/api/routers/workflows.py) (`run_workflow`)
- **Scenario:** Workflows with slow `AIOperationNode` or `ActionNode` calls execute synchronously inside `_trigger_workflows()` and `POST /api/workflows/{id}/run`, blocking the monitoring cycle or HTTP worker.
- **Recommended fix:** Acceptable for prototype; for production, enqueue `WorkflowRun` as `pending` and execute via a background worker.
- **Type:** Code change (deferred/architectural).

### WF-AUD-005 (Medium) — `error_message` is not sanitized in `_run_out()`
- **Affected:** [api/routers/workflows.py](file:///e:/NEW DOWNLOADS/website-monitoring-agent/website-monitoring-agent/api/routers/workflows.py) (`_run_out`)
- **Scenario:** `_run_out()` redacts sensitive keys in `output_json`, but returns `WorkflowRun.error_message` and `WorkflowNodeRun.error_message` verbatim. If an upstream exception includes a URL with query tokens, it could surface in the API response.
- **Recommended fix:** Truncate and redact URLs/tokens in `error_message` before persistence or in `_run_out()`.
- **Type:** Code change + tests.

### WF-AUD-006 (Low) — Testing gaps
- **Affected:** `tests/core/`, `tests/api/`
- **Missing coverage:** Process crash mid-node leaving `running` state; concurrent `WorkflowRunner.run()` calls on the same `WorkflowRun`; expired `ApprovalRequest` triggering `resume_workflow_from_approval()`.
- **Type:** Additional tests (after fixing `WF-AUD-001`..`003`).

---

## 2. Prioritized Top 5 Issues & Recommended First Corrective Task

1. **WF-AUD-001 (High):** Stale `running` `WorkflowRun` recovery on crash.
2. **WF-AUD-002 (High):** Atomic claim in `WorkflowRunner.run()` to prevent concurrent execution.
3. **WF-AUD-003 (High):** Trigger `resume_workflow_from_approval()` when `ApprovalService._expire_stale()` expires a request.
4. **WF-AUD-005 (Medium):** Redact/sanitize `error_message` in `_run_out()`.
5. **WF-AUD-004 (Medium):** Background execution for long-running workflows.

**Recommended First Corrective Task:** Fix `WF-AUD-003` (wire `_expire_stale()` to `resume_workflow_from_approval()`) and `WF-AUD-002` (atomic claim in `WorkflowRunner.run()`), with regression tests for expired-approval workflow failure/branching and concurrent run claims.
