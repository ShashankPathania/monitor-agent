export interface TokenResponse {
  access_token?: string;
  token_type?: string;
  email: string;
  detail?: string;
  role?: string;
}

export interface CurrentUser {
  id: number;
  email: string;
  role: string;
}

export interface AdminUser {
  id: number;
  email: string;
  role: string;
  is_active: boolean;
  created_at: string;
  site_count: number;
}

export interface AdminSite {
  id: number;
  user_id: number;
  user_email: string;
  instruction: string;
  schedule_cron: string;
  active: boolean;
  last_checked_at: string | null;
}

export interface Site {
  id: number;
  instruction: string;
  url: string | null;
  threshold: number;
  schedule_cron: string;
  use_case: string;
  tags: string[];
  active: boolean;
  screenshot_enabled: boolean;
  created_at: string;
  last_checked_at: string | null;
  last_change_score: number | null;
  monitoring_intent?: MonitoringIntentInfo | null;
}

export interface MonitoringIntentInfo {
  entity_name: string;
  entity_type: string;
  metric_name: string;
  metric_type: string;
  unit?: string | null;
  currency?: string | null;
  symbol?: string | null;
  comparison_strategy: string;
  threshold?: number | null;
  threshold_direction?: string;
  extraction_strategy: string;
  confidence: number;
  is_ambiguous?: boolean;
  ambiguity_reason?: string | null;
}

export interface EntityComparisonInfo {
  entity_name: string;
  entity_type: string;
  metric_name: string;
  metric_type: string;
  previous_value: string | number | null;
  current_value: string | number | null;
  absolute_change: number | null;
  percent_change: number | null;
  direction: "increase" | "decrease" | "unchanged" | "changed" | null;
  unit?: string | null;
  currency?: string | null;
  extraction_status: string;
  extraction_method?: string | null;
  confidence: number;
  failure_reason?: string | null;
  added_items?: Array<{ id: string; title: string; url?: string }>;
  removed_items?: Array<{ id: string; title: string; url?: string }>;
  modified_items?: Array<{ id: string; before: { title: string }; after: { title: string } }>;
  has_entity_change?: boolean;
}

export interface Snapshot {
  id: number;
  scraped_at: string;
  content_hash: string;
  content_length: number;
  status: string;
  error_message: string | null;
}

export interface Change {
  id: number;
  detected_at: string;
  change_score: number;
  added_lines: number;
  removed_lines: number;
  modified_lines: number;
  diff_summary: string | null;
  alert_sent: boolean;
  action_deliveries: ActionDelivery[];
  old_snapshot_id: number | null;
  new_snapshot_id: number | null;
  change_metric: "entity_percent" | "entity_percent_unavailable" | "entity_absolute" | "collection_count" | "state_change" | "meaningful_change" | "content" | string;
  metric_value: number | null;
  metric_label: string;
  entity_price?: EntityPriceInfo | null;
  entity_comparison?: EntityComparisonInfo | null;
  monitoring_intent?: MonitoringIntentInfo | null;
}

export interface EntityPriceInfo {
  entity: string;
  symbol: string;
  quote_currency: string;
  previous_price: number | null;
  current_price: number | null;
  absolute_change: number | null;
  percent_change: number | null;
  direction: "increase" | "decrease" | "unchanged" | null;
  extraction_status: string;
  failure_reason: string | null;
  confidence?: number;
  source_method?: string | null;
  timestamp?: string | null;
  source_url?: string | null;
}

export interface ActionDelivery {
  action_type: string;
  status: string;
  attempt_count: number;
  next_attempt_at: string | null;
  error_category: string | null;
  error_code: string | null;
  approval_request_id: number | null;
  legacy: boolean;
}

export interface SiteHistory {
  site: Site;
  snapshots: Snapshot[];
  changes: Change[];
}

export interface Stats {
  total_sites: number;
  active_sites: number;
  changes_this_week: number;
  alerts_sent_this_week: number;
  successful_action_deliveries_this_week: number;
  failed_action_deliveries_this_week: number;
  pending_action_deliveries: number;
  avg_change_score: number;
  use_case_breakdown: Record<string, number>;
}

export interface Diff {
  old_content: string | null;
  new_content: string | null;
  change_id: number;
  change_score: number;
  diff_summary: string | null;
  structured_changes: StructuredChange[];
  change_metric: "entity_percent" | "entity_percent_unavailable" | "entity_absolute" | "collection_count" | "state_change" | "meaningful_change" | "content" | string;
  metric_value: number | null;
  metric_label: string;
  entity_price?: EntityPriceInfo | null;
  entity_comparison?: EntityComparisonInfo | null;
  monitoring_intent?: MonitoringIntentInfo | null;
}

export interface StructuredChange {
  name: string;
  before: string;
  after: string;
  unit?: string | null;
  status: "changed" | "added" | "removed" | string;
  numeric_change?: number | null;
  percent_change?: number | null;
}

export type WorkflowNodeType =
  | "condition"
  | "transform"
  | "ai_operation"
  | "action"
  | "approval"
  | "wait";

export interface WorkflowNodeJson {
  id: string;
  type: WorkflowNodeType;
  expression?: Record<string, unknown>;
  mappings?: Record<string, string>;
  operation?: "classify" | "summarize" | "extract";
  prompt_template?: string;
  output_schema?: Record<string, unknown> | null;
  handler?: "email" | "slack" | "notion" | "github" | "n8n" | "webhook" | "google_sheets";
  payload_template?: Record<string, unknown>;
  policy?: "always" | "high_risk" | "never";
  action_node_id?: string;
  delay_seconds?: number;
}

export interface WorkflowEdgeJson {
  from: string;
  to: string;
  branch?: string | null;
}

export interface WorkflowDefinitionJson {
  schema_version: "1.0";
  name: string;
  trigger: {
    type: "site_change" | "schedule" | "manual";
    site_id?: number | null;
    schedule_cron?: string | null;
  };
  nodes: WorkflowNodeJson[];
  edges: WorkflowEdgeJson[];
}

export interface Workflow {
  id: number;
  user_id: number;
  site_id: number | null;
  name: string;
  description: string | null;
  enabled: boolean;
  current_version_id: number | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface WorkflowVersion {
  id: number;
  workflow_id: number;
  version_number: number;
  definition_json: WorkflowDefinitionJson;
  is_published: boolean;
  created_at: string | null;
}

export type WorkflowRunStatus =
  | "pending"
  | "running"
  | "waiting"
  | "completed"
  | "failed"
  | "cancelled";

export interface WorkflowNodeRun {
  node_id: string;
  node_type: string;
  status: string;
  attempt_count: number;
  output_json: Record<string, unknown> | null;
  error_message: string | null;
  started_at: string | null;
  completed_at: string | null;
}

export interface WorkflowRun {
  id: number;
  run_id: string;
  workflow_id: number;
  workflow_version_id: number;
  trigger_type: string;
  status: WorkflowRunStatus;
  current_node_id: string | null;
  error_message: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string | null;
  nodes?: WorkflowNodeRun[];
}

export interface ApprovalRequest {
  id: number;
  run_id: string | null;
  site_id: number | null;
  action_type: string;
  risk_score: number;
  status: "pending" | "resolving" | "approved" | "rejected" | "expired" | "failed" | string;
  created_at: string | null;
  resolved_at: string | null;
  resolved_by: number | null;
  error_message: string | null;
  output: Record<string, unknown> | null;
}

export interface ApprovalActionResult {
  success: boolean;
  message: string;
  output: Record<string, unknown> | null;
  type: string;
}

export interface SiteIntegrations {
  site_id: number;
  actions_enabled: string[];
  integration_config: Record<string, unknown>;
  slack_webhook_masked: string;
  notion_token_masked: string;
  github_token_masked: string;
  n8n_webhook_url_masked: string;
}

export interface SiteIntegrationsUpdate {
  actions_enabled?: string[];
  integration_config?: Record<string, unknown>;
  slack_webhook?: string;
  notion_token?: string;
  github_token?: string;
  n8n_webhook_url?: string;
}

export interface UserIntegration {
  id: number;
  provider: string;
  auth_type: string;
  display_name: string;
  external_account_id: string | null;
  status: string;
  scopes: string[] | null;
  metadata_json: Record<string, unknown> | null;
  token_expires_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface ApiKeyIntegrationCreate {
  provider: "n8n" | "webhook" | "slack" | "notion" | "github";
  display_name: string;
  endpoint_url?: string;
  api_key?: string;
  webhook_secret?: string;
  webhook_auth_type?: "none" | "bearer" | "basic" | "hmac_sha256" | "api_key_header";
}

export interface OAuthStartResponse {
  auth_url: string;
}

export interface IntegrationTestResponse {
  ok: boolean;
  provider: string;
  display_name: string;
}

export interface GoogleSpreadsheetItem {
  id: string;
  name: string;
  mime_type: string | null;
  modified_time: string | null;
}

export interface GoogleWorksheetItem {
  sheet_id: number | null;
  title: string;
  index: number | null;
  row_count: number | null;
  column_count: number | null;
}

export interface IntegrationResourceList<T = Record<string, unknown>> {
  resource_type: string;
  items: T[];
  next_page_token: string | null;
}

export interface GlobalPauseResponse {
  automation_paused: boolean;
}

export interface AutomationMonitor {
  id: number;
  name: string;
  url: string | null;
  active: boolean;
  schedule_cron: string;
  last_checked_at: string | null;
}

export interface AutomationWorkflow {
  id: number;
  name: string;
  enabled: boolean;
  site_id: number | null;
  trigger_type: string;
  schedule_cron: string | null;
}

export interface AutomationWorkflowRun {
  id: number;
  run_id: string;
  workflow_id: number;
  workflow_name: string | null;
  status: string;
  trigger_type: string;
  created_at: string;
  updated_at: string;
  resume_at: string | null;
  error_message: string | null;
}

export interface AutomationMonitoringRun {
  run_id: string;
  site_id: number;
  site_name: string;
  status: string;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  updated_at: string;
}

export interface AutomationOverview {
  automation_paused: boolean;
  platform_global_paused: boolean;
  monitors: AutomationMonitor[];
  workflows: AutomationWorkflow[];
  workflow_runs: AutomationWorkflowRun[];
  monitoring_runs: AutomationMonitoringRun[];
}

export interface AdminAutomationStatus {
  global_automation_paused: boolean;
  updated_at: string;
  active_monitors_count: number;
  total_monitors_count: number;
  enabled_workflows_count: number;
  total_workflows_count: number;
  pending_workflow_runs_count: number;
  waiting_workflow_runs_count: number;
  running_workflow_runs_count: number;
  retry_scheduled_actions_count: number;
  users_paused_count: number;
}

export interface WorkflowVariableItem {
  path: string;
  token: string;
  category: string;
  group?: string;
  node_id?: string;
  label: string;
  short_label: string;
  type: string;
  description: string;
}

export interface WorkflowVariableValidationError {
  expression: string;
  path?: string;
  message: string;
}

export interface WorkflowVariableCatalog {
  trigger_type: string;
  target_node_id: string | null;
  categories: string[];
  aliases: Record<string, string>;
  variables: WorkflowVariableItem[];
  sample_context: Record<string, unknown>;
  latest_run_context?: Record<string, unknown>;
  latest_run_id?: string;
  validation_errors?: WorkflowVariableValidationError[];
}

export interface WorkflowTemplate {
  id: string;
  name: string;
  description: string;
  requires_google_sheets: boolean;
  definition: WorkflowDefinitionJson;
}
