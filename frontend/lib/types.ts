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
  change_metric: "entity_percent" | "meaningful_change" | "content" | string;
  metric_value: number | null;
  metric_label: string;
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
  change_metric: "entity_percent" | "meaningful_change" | "content" | string;
  metric_value: number | null;
  metric_label: string;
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
