# Monitor Agent — Final Security and Reliability Sign-Off

## Executive summary

**Overall: PARTIAL. Production readiness for a visual workflow automation engine is not signed off.**

The current source implements substantial protections: backend Docker exclusions, MCP tenant checks, escaped email output, pinned direct HTTP requests, durable monitoring/action state, approved-payload snapshots, bounded retries, and SQLite foreign-key enforcement. The focused isolated regression run passed, and Compose syntax validation passed.

Four tasks remain partial:

1. The frontend build context does not exclude database files and SQLite sidecars.
2. Direct outbound requests are protected, but Firecrawl performs monitored-page fetches remotely and its DNS, redirects, and egress cannot be controlled locally.
3. Browser limits do not bound an unknown-length response while it is downloading; screenshot output bytes are checked after capture.
4. PostgreSQL foreign-key behavior was not exercised against a PostgreSQL server.

**Decision:** It is reasonable to continue development in an isolated prototype, but not to expose the visual automation engine to arbitrary user-controlled pages or production tenants until browser resource enforcement and the Firecrawl egress boundary have an acceptable mitigation.

## Verification matrix

| Task | Result | Independent findings |
|---|---|---|
| SEC-01 — Backend Docker context | **PASS** | The backend ignore file excludes environment/credential files, SQLite databases and sidecars, VCS directories, virtual environments, caches, logs, build products, uploads, screenshots, and runtime data. The backend Dockerfile copies the context broadly, so these exclusions are consequential. Compose uses the root context for API, scheduler, and MCP. No image was built or inspected. See [.dockerignore](./.dockerignore#L1), [Dockerfile](./Dockerfile#L5), and [docker-compose.yml](./docker-compose.yml#L6). |
| SEC-01A — Frontend Docker context | **PARTIAL** | The frontend ignore file excludes environment/credential files, Git directories, `node_modules`, `.next`, logs, temporary files, uploads, screenshots, and runtime output, but does **not** exclude database files, SQLite journals/WAL/SHM files, Python environments, or Python/test caches. The frontend Dockerfile uses `COPY . .`; a local database placed in this context could therefore enter the builder context. The filename scan did not establish that such a file is currently present. No frontend image build was performed. See [frontend/.dockerignore](./frontend/.dockerignore#L1) and [frontend/Dockerfile](./frontend/Dockerfile#L3). |
| SEC-02 — MCP Compose secret configuration | **PASS** | MCP, API, and scheduler all load `config/.env`; the example template documents `MCP_API_KEY`, and the README directs operators to generate and store it there. `mcp.auth` fails at import/startup with a clear missing-key error. `docker compose config --quiet` passed. Actual container startup with present and absent credentials was not performed. See [docker-compose.yml](./docker-compose.yml#L6), [config/.env.example](./config/.env.example#L130), [mcp/auth.py](./mcp/auth.py#L9), and [README.md](./README.md#L130). |
| SEC-03 — Email HTML rendering | **PASS** | Dynamic text values are HTML-escaped; the link target accepts only HTTP(S), rejects malformed/user-info URLs, percent-encodes unsafe URL characters, and is escaped for the HTML attribute. Hostile script/event-handler/quote/ampersand inputs are parsed and asserted inert. Focused test passed. See [gmail_notifier.py](./src/modules/gmail_notifier.py#L77) and [test_email_localization.py](./tests/test_email_localization.py#L36). |
| SEC-04 — Central outbound URL security / SSRF | **PARTIAL** | Direct HTTP(S) requests validate all resolved addresses, reject prohibited ranges, pin the selected address, revalidate redirects, disable environment proxies, enforce timeouts and cap response bodies. Webhook, n8n, GitHub, Notion, Slack, and Playwright paths use the shared protections. Firecrawl only validates the target locally before submitting it: its remote fetch may resolve differently, follow redirects, or access destinations outside local control. The README documents this boundary and recommends provider-side egress restrictions. Mocked tests cover prohibited IPs, DNS changes, redirects, malformed URLs, and bounded direct responses; no real network was used. See [outbound.py](./core/security/outbound.py#L107), [webhook.py](./core/actions/handlers/webhook.py#L71), [screenshot.py](./core/visual/screenshot.py#L77), [firecrawl_scraper.py](./src/modules/firecrawl_scraper.py#L184), and [README.md](./README.md#L232). |
| SEC-04A — Browser and Firecrawl resource limits | **PARTIAL** | Configurable navigation, request-count, response, DOM, pixel, screenshot-output, Firecrawl response/content/metadata, search, batch, and extraction limits exist. Firecrawl’s local API body is streamed and capped before JSON parsing. However, Playwright checks unknown or inaccurate response lengths only after a response completes, and checks screenshot output bytes after capture/write. These checks do not prove a large page cannot exhaust memory or temporary storage before rejection; the README explicitly acknowledges the response-body limitation. Mocked tests verify rejection behavior, not a pre-download memory ceiling. See [screenshot.py](./core/visual/screenshot.py#L160), [firecrawl_scraper.py](./src/modules/firecrawl_scraper.py#L50), [test_screenshot.py](./tests/core/test_screenshot.py#L269), [test_local_scraper.py](./tests/test_local_scraper.py#L122), and [README.md](./README.md#L241). |
| SEC-05 — Tenant-scoped MCP authorization | **PASS** | MCP calls require the API key middleware and a REST bearer token resolved server-side. The tool path scopes the monitor query to the authenticated actor, checks enabled actions, uses the approval service for approval-required operations, and returns equivalent authorization failures for missing and cross-tenant sites. Tests cover invalid credentials, cross-tenant access, disabled actions, normal authorized access, persisted approvals, and JWT identity. See [auth.py](./mcp/auth.py#L9), [transport.py](./mcp/transport.py#L27), [server.py](./mcp/server.py#L34), and [test_mcp_server.py](./tests/mcp/test_mcp_server.py#L190). |
| REL-01 — Persistent monitoring run state | **PASS** | `MonitoringRun` stores lifecycle state, timestamps, failure data, site association, metadata, and indexes; legal transitions are enforced by the service. Startup creates missing tables and applies the additive action schema migrations. Tests cover creation, transition rejection, failure persistence, and re-reading from a new session. See [models.py](./db/models.py#L246), [monitoring_runs.py](./core/monitoring_runs.py#L30), [base.py](./db/base.py#L35), and [test_monitoring_runs.py](./tests/core/test_monitoring_runs.py#L67). |
| REL-02 — Resumable monitoring orchestration | **PASS** | Capture, analysis, and action stages persist references and resume from the earliest safe stage. Per-site leases prevent concurrent run corruption; a dispatch marker makes interrupted action dispatch require reconciliation instead of automatic replay. Orchestrator and run-service tests cover restart-compatible recovery and failures around capture/action dispatch. See [orchestrator.py](./core/orchestrator.py#L111), [monitoring_runs.py](./core/monitoring_runs.py#L61), and [test_monitoring_runs.py](./tests/core/test_monitoring_runs.py#L180). |
| REL-03 — Durable action delivery records | **PASS** | Every durable action path uses `ActionExecution` with idempotency identity, state, attempts, timestamps, safe error fields, and bounded provider metadata. The execution/attempt rows are committed before external callbacks, so the handler is not called inside an open database transaction. `NotificationLog` is documented as legacy rather than dual-written. Tests cover success, failure, unknown outcomes, associations, and safe persistence. See [executions.py](./core/actions/executions.py#L48), [models.py](./db/models.py#L300), [test_action_executions.py](./tests/core/test_action_executions.py#L49), and [README.md](./README.md#L590). |
| REL-04 — Reliable retries and idempotency | **PASS** | Retry scheduling is durable, bounded to five attempts, uses jittered exponential backoff capped at 30 minutes, and atomically claims due records. Known-safe failures may retry; uncertain outcomes for the built-in non-idempotent providers become `outcome_unknown` and are not blindly replayed. Tests cover exhaustion, concurrent claims, interrupted claims, and uncertainty. See [retry_policy.py](./core/actions/retry_policy.py#L7), [executions.py](./core/actions/executions.py#L297), and [test_action_retries.py](./tests/core/test_action_retries.py#L442). |
| REL-05 — Reconcile delivery outcomes | **PASS** | History and statistics query persisted execution/approval outcomes, report multiple action types independently, distinguish pending/failed/successful states, and retain a legacy email fallback. A restart-oriented test verifies history and statistics after opening a new session. See [monitor.py](./api/routers/monitor.py#L398), [monitor.py](./api/routers/monitor.py#L504), and [test_monitor_deliveries.py](./tests/api/test_monitor_deliveries.py#L53). |
| REL-03A — Reconcile attempts on run failure | **PASS** | Run settlement updates executing executions and their active attempts to `outcome_unknown`, clears claims/leases, and commits as one transaction. Claim-token checks prevent stale workers from replacing reconciliation. Tests inject settlement failure and verify rollback and stale-worker rejection. See [monitoring_runs.py](./core/monitoring_runs.py#L596) and [test_monitoring_runs.py](./tests/core/test_monitoring_runs.py#L247). |
| REL-03B — Action referential integrity | **PARTIAL** | SQLite foreign keys are enabled on every application-created SQLite connection; attempts use `ON DELETE CASCADE`, and admin site/user deletion explicitly deletes attempt history with executions in the same transaction. SQLite cascade/rollback and PostgreSQL DDL compilation tests pass. No PostgreSQL server was available or exercised, so runtime compatibility remains unverified. Existing orphan rows are not automatically removed; the README directs operators to inspect them. See [base.py](./db/base.py#L20), [models.py](./db/models.py#L379), [admin.py](./api/routers/admin.py#L30), [test_models.py](./tests/db/test_models.py#L116), and [README.md](./README.md#L575). |
| REL-04A — Preserve approved proposal payloads | **PASS** | Proposals are versioned, schema-bound, signed, and persisted; credential fields are separately encrypted/redacted. Retry verifies both approval and execution snapshots and executes the restored persisted proposal rather than calling `propose()` again. Tests change webhook configuration after approval and verify the originally approved destination/signature is used; malformed, tampered, and outdated snapshots fail closed. See [proposal_snapshot.py](./core/approvals/proposal_snapshot.py#L83), [retry_worker.py](./core/actions/retry_worker.py#L165), and [test_action_retries.py](./tests/core/test_action_retries.py#L491). |
| REL-04B — Non-monitoring action retry behavior | **PASS** | Direct MCP actions persist retry context and signed proposals without requiring `change_id`; retries re-check owner, active site, and enabled action. Slack approval notifications retry only while referenced approvals remain pending/resolving and the destination is unchanged. SMTP email and approval-email deliveries are persisted but explicitly non-retryable. Tests cover direct MCP retry, approval notification retry, single-worker claims, uncertain outcomes, and SMTP policy. See [executions.py](./core/actions/executions.py#L68), [retry_worker.py](./core/actions/retry_worker.py#L107), [notifier.py](./core/approvals/notifier.py#L30), [test_action_retries.py](./tests/core/test_action_retries.py#L180), and [README.md](./README.md#L580). |

## Behavioral test coverage

The audit ran a focused, isolated suite (all database fixtures used in-memory SQLite or temporary SQLite files; HTTP/browser integrations were mocked):

```text
$env:MCP_API_KEY = 'test-only-mcp-key'
& 'E:\NEW DOWNLOADS\website-monitoring-agent\.venv\Scripts\python.exe' -m pytest -q `
  tests\core\test_action_retries.py `
  tests\core\test_action_executions.py `
  tests\core\test_monitoring_runs.py `
  tests\core\test_outbound.py `
  tests\core\test_screenshot.py `
  tests\core\test_orchestrator.py `
  tests\api\test_admin.py `
  tests\api\test_monitor_deliveries.py `
  tests\mcp\test_mcp_server.py `
  tests\mcp\test_mcp_tools.py `
  tests\db\test_models.py `
  tests\test_local_scraper.py `
  tests\test_email_localization.py
```

**Result: 136 passed, 805 warnings, 16.05 seconds.** Warnings include Pydantic configuration and `datetime.utcnow()` deprecations. No test in this selected run performs live email delivery, Google Sheets access, browser navigation, or external HTTP calls.

The required scenarios are covered as follows:

| Scenario | Evidence / result |
|---|---|
| Approved configuration changes before retry | Passed: original signed webhook URL and signing payload are replayed; see `test_action_retries.py`. |
| Run fails during an executing action | Passed: execution and attempt both reconcile to `outcome_unknown`; claims clear and stale completion is rejected. |
| Delete execution and reconcile attempts | Passed for SQLite and admin deletion; PostgreSQL DDL is compiled, not runtime-tested. |
| Oversized browser page/resource/screenshot | Rejection paths tested with mocks; **pre-download memory exhaustion is not ruled out**. |
| Oversized Firecrawl response | Passed for declared and chunked responses without `Content-Length`. |
| Direct MCP action without change ID | Passed using signed persisted snapshot and owner revalidation. |
| Approval notification retry policy | Passed for Slack retry with pending approval; SMTP approval email is explicitly not retried. |
| Two workers claim one action | Passed: second atomic claim returns no action. |
| Uncertain non-idempotent action | Passed: remains `outcome_unknown` and is not replayed. |
| Both Docker contexts exclude local artifacts | Backend rules verified; frontend database/journal rules are missing. No image build performed. |
| Monitoring recovery after restart | Passed with new-session retrieval and resumed run tests. |
| REST/MCP authorization | Passed for MCP bearer identity, API key, cross-tenant access, disabled actions, and approval paths. |

### Regression comparison and test safety

The audit’s **136 tests are not directly comparable** with the reported historical 226-test baseline or the prior 114 focused-test count: the selected files and code state differ. The earlier reported 367-test run was not repeated for this audit.

The README calls the full suite hermetic, but [test_gmail_notifier.py](./tests/test_gmail_notifier.py#L12) calls `send_notification()` and [test_sheets_manager.py](./tests/test_sheets_manager.py#L12) can authenticate to Google when credentials are available. These legacy tests were deliberately excluded. Do not run blanket `pytest` in an environment with live credentials until they are mocked or explicitly gated.

## Residual defects and limitations

1. **High — Browser download-time resource exhaustion remains possible.** An unknown or inaccurate `Content-Length` is checked after the response finishes; screenshot-byte enforcement also occurs after the screenshot is written. Request-count, DOM, pixel, and time caps reduce exposure but do not establish a hard memory/disk cap during transfer or capture. This limitation is documented in [README.md](./README.md#L249).
2. **High — Firecrawl remote fetch is outside local SSRF enforcement.** A locally validated URL can resolve or redirect differently on provider infrastructure. Provider-side egress isolation is required for strong internal-network protection; the README documents this explicitly at [README.md](./README.md#L257).
3. **Medium — Frontend Docker ignore coverage is incomplete.** Add database/SQLite-journal and relevant cache/environment patterns before treating that build context as strict. No frontend image build was performed.
4. **Medium — PostgreSQL runtime behavior is unverified.** The schema’s cascade DDL compiles for PostgreSQL, but no PostgreSQL integration test ran.
5. **Medium — Full-suite test hermeticity is overstated.** The two legacy integration-style tests above may make real outbound calls when local credentials exist; the focused audit run excluded them.
6. **Operational — A local credential was unintentionally surfaced in diagnostic tool output during this audit.** Its value is not reproduced in this report or final response. Treat it as exposed and rotate it promptly; do not rely on the current copy.

## Verification not performed

- Docker image builds, image-content inspection, and runtime Compose startup were not performed. `docker compose config --quiet` **passed** without building or printing resolved configuration.
- Missing/present MCP-key container startup behavior was inspected in code/configuration but not exercised in a running container.
- No PostgreSQL server was available for migration, FK, or concurrent-claim integration testing.
- No real Firecrawl provider fetch or external network request was made; those boundaries were tested with mocks.
- No browser stress test measured peak browser-process memory or temporary-disk use for unknown-length, adversarial responses.
- The full suite was not run because its legacy email/Sheets tests can make external calls.

## Production-readiness assessment

The tenant authorization, durable run/action state, approved-payload integrity, retry safety, and SQLite referential integrity are materially stronger and have focused regression evidence. However, the remaining browser resource window and remote Firecrawl egress boundary are directly relevant to a visual automation engine that will navigate user-controlled pages. The frontend Docker context is also not yet strict for local database artifacts.

**Is the security and reliability foundation sufficiently complete to begin building the visual workflow automation engine?**

**Not for production-facing or arbitrary-site execution yet.** Development of a constrained prototype can proceed, but production rollout should wait for a hard browser resource strategy, an explicit provider-side Firecrawl egress decision, and the frontend ignore gaps to be closed. Re-run the regression suite only after the external-call tests are made hermetic, and rotate the credential surfaced during this audit.
